"""Existing parent consultations operate only on an isolated store and never launch a model."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import unittest
from unittest.mock import patch

import test_work as fixtures


class PeerTests(unittest.TestCase):
  setUp = fixtures.WorkTests.setUp
  tearDown = fixtures.WorkTests.tearDown
  run_work = fixtures.WorkTests.run_work

  def offer(self, **changes):
    native="native-B"
    sid="codex-"+hashlib.sha256(native.encode()).hexdigest()[:32]
    return self.run_work("offer", **({"project":"p","session_id":sid,"host":"codex","subject":"replay validation",
                         "native_session_id":native,"task_id":"t"} | changes))

  def prepare(self):
    peer=self.offer()
    self.run_work("configure", task_id="t",enabled=True)
    return {"project":"p","session_id":"sender","task_id":"t","target_session":peer["session_id"],
            "question":"Which commit and evidence?"}

  def test_directory_provenance_evidence_freshness_and_scope(self):
    peer=self.offer()
    self.run_work("publish", id="a",project="p",task_id="t",session_id="native-B",summary="audit",
                  evidence="verified",files=[str(self.file)])
    args=dict(session_id="sender",project="p",query="audit",host="codex")
    found=self.run_work("discover",**args)
    self.assertEqual(found["artifacts"][0]["freshness"],"unchanged")
    self.assertEqual(found["peers"][0]["target_session"],peer["session_id"])
    self.assertTrue(found["peers"][0]["accepting_questions"])
    self.assertGreater(found["peers"][0]["last_activity_at"],0)
    self.assertEqual(self.run_work("discover",**dict(args,project="other"))["peers"],[])
    self.assertEqual(self.run_work("discover",**dict(args,host="dsh"))["peers"],[])
    self.assertEqual(self.run_work("discover",**dict(args,session_id=peer["session_id"]))["peers"],[])
    self.file.write_text("later revision")
    self.assertEqual(self.run_work("discover",**args)["artifacts"][0]["freshness"],"stale")
    with patch.dict("os.environ",{"DELEGATE_WORKER":"1"}), self.assertRaisesRegex(ValueError,"parent-session"):
      self.offer()
    with self.assertRaisesRegex(ValueError,"identity"):
      self.offer(native_session_id="forged")

  def test_consent_budget_and_one_notice_per_direction_under_concurrency(self):
    a=self.prepare(); sender=a["session_id"]; target=a["target_session"]
    for change in ({"target_session":"unknown"},{"project":"other"},{"artifact_versions":{"unpublished":1}},
                   {"parent_request":"prior"},{"target_session":sender}):
      with self.assertRaises(ValueError):self.run_work("consult",**(a|change))
    with ThreadPoolExecutor(max_workers=2) as pool:
      sent=list(pool.map(lambda _:self.run_work("consult",**a),range(2)))
    self.assertEqual(sent[0],sent[1]);rid=sent[0]["id"]
    self.assertEqual(self.run_work("withdraw",session_id=target)["accepting_questions"],False)
    self.assertEqual(self.run_work("consult",**a)["id"],rid)
    with self.assertRaises(ValueError):self.run_work("consult",**dict(a,question="new question"))
    self.offer()
    with self.assertRaisesRegex(ValueError,"budget"):self.run_work("consult",**dict(a,question="new question"))
    def notices(session):
      with ThreadPoolExecutor(max_workers=2) as pool:
        events=list(pool.map(lambda _:self.run_work("notices",session_id=session),range(2)))
      self.assertEqual(sorted(e["status"] for e in events),["ready","waiting"])
      return next(e for e in events if e["status"]=="ready")
    n=notices(target)
    self.assertEqual((n["id"],n["kind"],n["next_call"]["arguments"]["am_root"]),(rid,"question",str(self.root)))
    with self.assertRaises(ValueError):self.run_work("reply",session_id=sender,id=rid,reply="wrong")
    with self.assertRaises(ValueError):self.run_work("read",session_id="other",id=rid)
    self.assertEqual(self.run_work("read",session_id=target,id=rid)["question"],a["question"])
    for _ in range(2):self.assertEqual(self.run_work("reply",session_id=target,id=rid,reply="commit, report")["status"],"answered")
    self.assertEqual(notices(sender)["kind"],"answer")
    self.assertEqual(self.run_work("read",session_id=sender,id=rid)["reply"],"commit, report")
    with self.assertRaisesRegex(ValueError,"Conflicting"):self.run_work("reply",session_id=target,id=rid,reply="changed")
    self.assertEqual(self.run_work("notices",session_id=target)["status"],"waiting")

  def test_recovery_after_interrupted_publish_does_not_spend_or_wake_twice(self):
    a=self.prepare();target=a["target_session"]
    save=fixtures.work.save
    def interrupt(path,value):
      if path.name.startswith("request-"):raise OSError("interrupted")
      save(path,value)
    with patch.object(fixtures.work,"save",side_effect=interrupt), self.assertRaises(OSError):
      self.run_work("consult",**a)
    self.assertEqual(self.run_work("notices",session_id=target)["status"],"waiting")
    self.assertFalse((self.root/"work"/("mail-"+target+".json")).exists())
    rid=self.run_work("consult",**a)["id"]
    with patch.object(fixtures.work,"save",side_effect=interrupt), self.assertRaises(OSError):
      self.run_work("reply",id=rid,session_id=target,reply="checked")
    self.assertEqual(self.run_work("notices",session_id=a["session_id"])["status"],"waiting")
    self.run_work("reply",id=rid,session_id=target,reply="checked")
    self.assertEqual(self.run_work("notices",session_id=a["session_id"])["kind"],"answer")
    self.assertEqual(self.run_work("notices",session_id=target)["status"],"waiting")

  def test_explicit_read_consumes_only_its_own_cue(self):
    a=self.prepare();r=self.run_work("consult",**a)
    self.run_work("read",id=r["id"],session_id=a["session_id"])
    self.run_work("read",id=r["id"],session_id=a["target_session"])
    self.assertEqual(self.run_work("notices",session_id=a["target_session"])["status"],"waiting")
    self.run_work("reply",id=r["id"],session_id=a["target_session"],reply="yes")
    self.assertEqual(self.run_work("read",id=r["id"],session_id=a["session_id"])["status"],"answered")
    self.assertEqual(self.run_work("notices",session_id=a["session_id"])["status"],"waiting")

  def test_lost_notice_retries_same_id_until_addressed_read(self):
    a = self.prepare()
    target, sender = a["target_session"], a["session_id"]
    rid = self.run_work("consult", **a)["id"]
    with patch.object(fixtures.work.time, "time", return_value=1000):
      event = self.run_work("notices", session_id=target)
      self.assertEqual(event["kind"], "question")
      self.assertEqual(self.run_work("notices", session_id=target)["status"], "waiting")
    with patch.object(fixtures.work.time, "time", return_value=1001 + fixtures.work.NOTICE_RETRY_SECONDS):
      self.assertEqual(self.run_work("notices", session_id=target), event)
      self.run_work("read", session_id=target, id=rid)
      r = self.run_work("reply", session_id=target, id=rid, reply="available")
      self.assertIn("answered_at", r)
      self.assertNotIn("answer_read_at", r)
      self.assertEqual(self.run_work("notices", session_id=sender)["kind"], "answer")
      self.assertNotIn("answer_read_at", self.run_work("read", session_id=target, id=rid))
      settled = self.run_work("read", session_id=sender, id=rid)
    with patch.object(fixtures.work.time, "time", return_value=9999):
      self.assertEqual(self.run_work("read", session_id=sender, id=rid)["answer_read_at"], settled["answer_read_at"])
      self.assertEqual(self.run_work("notices", session_id=sender)["status"], "waiting")
      self.assertEqual(self.run_work("notices", session_id=target)["status"], "waiting")

  def test_busy_hook_leaves_unclaimed_cue_for_reconnected_parent(self):
    import fcntl
    a = self.prepare()
    rid = self.run_work("consult", **a)["id"]
    target = a["target_session"]
    with (self.root / "work/state.lock").open("r+") as lock:
      fcntl.flock(lock, fcntl.LOCK_EX)
      self.assertEqual(fixtures.work.try_parent_notice(self.root, target), {"status":"waiting"})
    self.assertEqual(fixtures.work.try_parent_notice(self.root, target)["id"], rid)
    self.assertEqual(self.run_work("notices", session_id=target)["status"], "waiting")

  def test_explicit_ack_survives_lost_read_response_and_lost_ack_receipt(self):
    a = self.prepare()
    target, sender = a["target_session"], a["session_id"]
    rid = self.run_work("consult", **a)["id"]
    self.run_work("reply", session_id=target, id=rid, reply="ready")
    with patch.object(fixtures.work.time, "time", return_value=1000):
      first = self.run_work("notices", session_id=sender)
      lost = self.run_work("read", id=rid, session_id=sender, explicit_ack=True)
      self.assertEqual(lost["ack_kind"], "answer")
      self.assertNotIn("answer_read_at", lost)
    with patch.object(fixtures.work.time, "time", return_value=1301):
      self.assertEqual(self.run_work("notices", session_id=sender), first)
      second = self.run_work("read", id=rid, session_id=sender, explicit_ack=True)
      self.assertEqual(second["reply"], "ready")
      with self.assertRaisesRegex(ValueError, "Unknown notification"):
        self.run_work("notice-ack", id=rid, session_id=target, kind="answer")
      with self.assertRaisesRegex(ValueError, "Unknown request"):
        self.run_work("notice-ack", id=rid, session_id="other", kind="answer")
      ack = self.run_work("notice-ack", id=rid, session_id=sender, kind="answer")
    with patch.object(fixtures.work.time, "time", return_value=2000):
      self.assertEqual(self.run_work("notice-ack", id=rid, session_id=sender, kind="answer"), ack)
      self.assertEqual(self.run_work("read", id=rid, session_id=sender, explicit_ack=True)["answer_read_at"], 1301)
      self.assertEqual(self.run_work("notices", session_id=sender), {"status":"waiting"})
