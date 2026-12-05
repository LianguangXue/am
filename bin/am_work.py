"""Quota-first local artifact exchange, bounded mail and receipt observers (no LLM)."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import time
from typing import Any

NOTICE_RETRY_SECONDS = 300

_READ_ONLY_ACTIONS = frozenset({"search", "get", "discover", "inbox", "stage-check"})


def key(value: object) -> str:
  """Validate and return a safe single-segment identifier.

  Args:
    value: Candidate identifier value.

  Returns:
    Validated identifier string.

  Raises:
    ValueError: If ``value`` is not a safe 1..100-character identifier.
  """
  if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", value):
    raise ValueError("Invalid identifier")
  return value


def read(path: Path, default: bytes | None = None) -> bytes | None:
  """Read a regular, non-symlink file up to 16 MiB without blocking on FIFOs.

  Args:
    path: Target file path.
    default: Value returned when ``path`` does not exist.

  Returns:
    Raw file bytes, or ``default`` if absent.

  Raises:
    ValueError: If ``path`` is not a regular file or exceeds 16 MiB.
  """
  try:
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
      if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
        raise ValueError("Expected regular file")
      raw = stream.read(16 * 1024 * 1024 + 1)
      if len(raw) > 16 * 1024 * 1024:
        raise ValueError("File exceeds 16 MiB; reference a producer manifest instead")
    return raw
  except FileNotFoundError:
    return default


def load(path: Path, default: Any = None) -> Any:
  """Load a JSON file safely, returning ``default`` when absent.

  Args:
    path: JSON file path to load.
    default: Value returned when ``path`` does not exist.

  Returns:
    Decoded JSON value or ``default``.
  """
  raw = read(path)
  return json.loads(raw) if raw is not None else default


def save(path: Path, value: Any) -> None:
  """Atomically persist JSON with flush and fsync.

  Args:
    path: Destination JSON file path.
    value: JSON-serializable object.
  """
  fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".work-")
  try:
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
      json.dump(value, stream, ensure_ascii=False)
      stream.flush()
      os.fsync(stream.fileno())
    os.replace(tmp, path)
  finally:
    if os.path.exists(tmp):
      os.unlink(tmp)


def fingerprints(files: Any) -> dict[str, str]:
  """Compute SHA-256 digests for 1..16 regular, non-symlink evidence files.

  Args:
    files: List of 1..16 file paths.

  Returns:
    Mapping from normalized absolute path string to SHA-256 hex digest.

  Raises:
    ValueError: If the list is invalid, contains symlinks, or misses files.
  """
  if not isinstance(files, list) or not 1 <= len(files) <= 16:
    raise ValueError("Nominate 1..16 evidence files/manifests")
  result: dict[str, str] = {}
  for name in files:
    if not isinstance(name, str) or not name.strip():
      raise ValueError("Invalid evidence path")
    path = Path(os.path.abspath(str(Path(name).expanduser())))
    if path.is_symlink():
      raise ValueError("Symlink evidence not supported")
    raw = read(path)
    if raw is None:
      raise ValueError("Evidence missing")
    result[str(path)] = hashlib.sha256(raw).hexdigest()
  return result


def freshness(card: dict[str, Any]) -> str:
  """Check whether all nominated files still match their recorded digests.

  Args:
    card: Artifact or stage card containing a ``files`` digest mapping.

  Returns:
    ``"unchanged"`` if every digest matches, otherwise ``"stale"``.
  """
  try:
    return "unchanged" if fingerprints(list(card["files"])) == card["files"] else "stale"
  except (OSError, ValueError):
    return "stale"


def stage_valid(root: Path, record: dict[str, Any]) -> bool:
  """Verify a stage record and its transitive dependencies remain unchanged.

  Args:
    root: Work directory under ``.agents``.
    record: Stage record dictionary.

  Returns:
    True when the stage and every dependency remain intact.
  """
  pending = [record]
  seen: set[str] = set()
  while pending:
    item = pending.pop()
    if item["id"] in seen:
      continue
    seen.add(item["id"])
    if len(seen) > 100 or freshness(item) != "unchanged":
      return False
    for dep in item["requires"]:
      child = load(root / ("stage-" + key(dep) + ".json"))
      if not child or child["task_id"] != record["task_id"]:
        return False
      pending.append(child)
  return True


HOSTS = ("claude", "codex", "dsh", "antigravity")


def versions(root: Path, project: str, refs: Any) -> dict[str, int]:
  """Resolve explicitly nominated artifact revisions within one project namespace."""
  if not isinstance(refs, dict) or len(refs) > 8:
    raise ValueError("artifact_versions must map up to eight artifact IDs to revisions")
  for ident, revision in refs.items():
    card = load(root / ("artifact-" + key(ident) + ".json"))
    if type(revision) is not int or not card or card["project"] != project or card["revision"] != revision:
      raise ValueError("Artifact project/revision mismatch; use get before consulting")
  return refs


def offer_peer(am: Path, root: Path, index: dict, data: dict) -> dict:
  sid, project = key(data["session_id"]), key(data["project"])
  host, native = data.get("host"), data.get("native_session_id")
  if host not in HOSTS:
    raise ValueError("Choose a known parent host")
  if native is not None:
    if not isinstance(native, str) or not 1 <= len(native) <= 200:
      raise ValueError("Invalid native session ID")
    hashed = host + "-" + hashlib.sha256(native.encode()).hexdigest()[:32]
    if sid != hashed and not (host == "claude" and sid == native):
      raise ValueError("Native session identity does not match the logical address")
  subject = data.get("subject")
  if not isinstance(subject, str) or not 1 <= len(subject.strip()) <= 240:
    raise ValueError("subject must describe the offered expertise in 1..240 characters")
  task = data.get("task_id")
  if task is not None and not (am / "tasks" / (key(task) + ".json")).is_file():
    raise ValueError("Unknown am task")
  peers = index.setdefault("peers", {})
  if native and any(other["host"] == host and other.get("native_session_id") == native and other["session_id"] != sid
                    for other in peers.values()):
    raise ValueError("This native conversation already offers a different logical address")
  if sid not in peers and len(peers) >= 1000:
    raise ValueError("Peer directory full; withdraw an obsolete offer")
  now = time.time()
  card = {"session_id":sid, "host":host, "native_session_id":native, "project":project, "subject":subject.strip(),
          "task_id":task, "artifact_versions":versions(root, project, data.get("artifact_versions", {})),
          "last_offered_at":now, "last_activity_at":now, "accepting_questions":True}
  peers[sid] = card
  save(root / "index.json", index)
  return card


def enqueue_notice(root: Path, sid: str, ident: str, kind: str) -> None:
  """Publish the event reference under the work lock before the corresponding request transition."""
  path = root / ("mail-" + key(sid) + ".json")
  queue = load(path, [])
  event = {"id":ident, "kind":kind}
  if not any(row["id"] == ident and row["kind"] == kind for row in queue):
    save(path, [*queue, event])


def dismiss_notice(root: Path, sid: str, ident: str, kind: str) -> None:
  """Explicitly reading/answering an event settles its cue across host delivery paths."""
  path = root / ("mail-" + sid + ".json")
  queue = load(path, [])
  pending = [r for r in queue if (r["id"], r["kind"]) != (ident, kind)]
  if len(pending) != len(queue):
    if pending:
      save(path, pending)
    else:
      path.unlink()


def take_notice(root: Path, sid: str) -> dict:
  """Lease one ready cue. Only its addressed read/reply settles delivery."""
  path = root / ("mail-" + sid + ".json")
  queue = load(path, [])
  now = time.time()
  stale = set()
  for index, event in enumerate(queue):
    retry_at = event.get("retry_at", 0)
    if now < retry_at <= now + NOTICE_RETRY_SECONDS:
      continue
    r = load(root / ("request-" + key(event["id"]) + ".json"))
    question = event["kind"] == "question"
    if (not r or not r.get("consultation") or event["kind"] not in {"question","answer"}
        or r.get("target_session" if question else "session_id") != sid
        or r.get("status") != ("queued" if question else "answered")
        or r.get("question_read_at" if question else "answer_read_at")):
      stale.add(index)
      continue
    event["retry_at"] = now + NOTICE_RETRY_SECONDS
    save(path, [row for i, row in enumerate(queue) if i not in stale])
    return {"status":"ready", "event_id":event["kind"] + "-" + r["id"], "id":r["id"], "kind":event["kind"],
            "session_id":sid, "task_id":r["task_id"], "project":r["project"],
            "next_call":{"name":"delegate_exchange","arguments":{"session_id":sid,"action":"read","payload":{"id":r["id"]}}}}
  if stale:
    keep = [row for i, row in enumerate(queue) if i not in stale]
    if keep:
      save(path, keep)
    else:
      path.unlink()
  return {"status":"waiting"}


def try_parent_notice(am: Path, sid: str) -> dict:
  """Fast parent hook entry point. A busy AM writer leaves the cue for the next safe point."""
  if os.environ.get("DELEGATE_WORKER"):
    raise ValueError("Peer consultation is a parent-session operation")
  root = am / "work"
  with (root / "state.lock").open("r+") as lock:
    try:
      fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
      return {"status":"waiting"}
    notice = take_notice(root, key(sid))
    if notice["status"] == "ready":
      notice["next_call"]["arguments"]["am_root"] = str(am)
    return notice


def execute(am: Path, action: str, data: dict[str, Any]) -> dict[str, Any]:
  """Execute one local artifact, mail, watch, or stage protocol action.

  Args:
    am: Path to the ``.agents`` store directory.
    action: Protocol verb.
    data: Validated request object.

  Returns:
    Protocol response dictionary.

  Raises:
    ValueError: On invalid arguments, conflicts, or unknown actions.
  """
  if os.environ.get("DELEGATE_WORKER") and action in {"offer", "withdraw", "consult", "read", "notice-ack", "notices"}:
    raise ValueError("Peer consultation is a parent-session operation")
  root = am / "work"
  root.mkdir(mode=0o700, exist_ok=True)
  lock_mode = fcntl.LOCK_SH if action in _READ_ONLY_ACTIONS else fcntl.LOCK_EX
  with (root / "state.lock").open("a", encoding="utf-8") as lock:
    fcntl.flock(lock, lock_mode)
    if action == "notices":
      notice = take_notice(root, key(data["session_id"]))
      if notice["status"] == "ready":
        notice["next_call"]["arguments"]["am_root"] = str(am)
      return notice
    if action in {"read", "notice-ack"}:
      sid = key(data["session_id"])
      path = root / ("request-" + key(data["id"]) + ".json")
      request = load(path)
      if not request or sid not in {request["session_id"], request["target_session"]}:
        raise ValueError("Unknown request for this session")
      target = sid == request["target_session"]
      kind = "question" if target else "answer"
      addressed = request.get("consultation") and (target or request["status"] == "answered")
      if action == "notice-ack" and (not addressed or data.get("kind") != kind):
        raise ValueError("Unknown notification for this session")
      if addressed:
        read_field = kind + "_read_at"
        if action == "read" and data.get("explicit_ack") is True:
          if not request.get(read_field) and (not target or request["status"] == "queued"):
            return {**request, "ack_kind":kind}
        else:
          # Legacy readers settle on read. New callers acknowledge after receiving the response.
          if not request.get(read_field):
            request[read_field] = time.time()
            save(path, request)
          dismiss_notice(root, sid, request["id"], kind)
      if action == "notice-ack":
        return {"id":request["id"], "kind":kind, "acknowledged":True}
      return request
    index = load(root / "index.json", {"artifacts": [], "requests": [], "watches": []})
    if action == "offer":
      return offer_peer(am, root, index, data)
    if action == "withdraw":
      sid = key(data["session_id"])
      index.get("peers", {}).pop(sid, None)
      save(root / "index.json", index)
      return {"session_id":sid, "accepting_questions":False}
    if action == "publish":
      ident, project = key(data["id"]), key(data["project"])
      key(data["task_id"])
      key(data["session_id"])
      if not (am / "tasks" / (data["task_id"] + ".json")).is_file():
        raise ValueError("Unknown am task")
      if not isinstance(data.get("summary"), str) or not 1 <= len(data["summary"]) <= 2000:
        raise ValueError("Summary must be 1..2000 characters")
      if not isinstance(data.get("evidence"), str) or not 1 <= len(data["evidence"]) <= 2000:
        raise ValueError("Validation evidence is required, at most 2000 characters")
      files = fingerprints(data["files"])
      path = root / ("artifact-" + ident + ".json")
      old = load(path)
      if old and (old["project"] != project or old["task_id"] != data["task_id"] or
                  old["session_id"] != data["session_id"] or data.get("expected_revision") != old["revision"]):
        raise ValueError("Artifact project/revision conflict")
      card = {k: data.get(k) for k in ("id", "project", "task_id", "session_id", "summary", "evidence")}
      card.update(files=files, revision=(old or {}).get("revision", 0) + 1, created_at=time.time())
      if ident not in index["artifacts"]:
        if len(index["artifacts"]) >= 1000:
          raise ValueError("Artifact index limit reached")
        index["artifacts"].append(ident)
      save(path, card)
      save(root / "index.json", index)
      return card
    if action in {"search", "get", "discover"}:
      project = key(data["project"])
      query = str(data.get("query", "")).lower()[:1000]
      ids = [key(data["id"])] if action == "get" else (index["artifacts"] if query.strip() else [])
      cards = []
      for ident in ids:
        c = load(root / ("artifact-" + ident + ".json"))
        if c and c["project"] == project:
          score = sum(term in (c["summary"] + " " + c["evidence"]).lower() for term in query.split())
          if action == "get" or score:
            cards.append((score, c))
      chosen = sorted(cards, key=lambda pair: (pair[0], pair[1]["created_at"]), reverse=True)[:3]
      result = {
        "artifacts": [
          {**c, "freshness": freshness(c)} if action == "get" else
          {k: c[k] for k in ("id", "project", "revision")} | {
            "summary": c["summary"][:500],
            "evidence": c["evidence"][:200],
            "freshness": "unchecked; use get to validate evidence",
          }
          for _, c in chosen
        ],
        "inference_calls": 0,
        "scope": "Only nominated evidence/manifests; unchanged is not a new validation",
      }
      if action == "discover":
        sid = key(data["session_id"])
        host = data.get("host")
        if host is not None and host not in HOSTS:
          raise ValueError("Unknown host filter")
        if chosen:
          best = chosen[0][1]
          locations = [(name, digest) for name,digest in best["files"].items() if len(name.encode()) <= 512][:3]
          result["artifacts"][0].update(freshness=freshness(best), session_id=best["session_id"],
                                       task_id=best["task_id"], files=dict(locations), file_count=len(best["files"]),
                                       evidence=best["evidence"])
        authors = {c["session_id"] for _, c in chosen}
        hits = {c["id"] for _, c in chosen}
        peers = []
        for peer in index.get("peers", {}).values():
          if peer["project"] != project or peer["session_id"] == sid or (host and peer["host"] != host):
            continue
          terms = " ".join([peer["subject"], peer.get("task_id") or "", *peer["artifact_versions"]]).lower()
          authored = bool({peer["session_id"], peer.get("native_session_id")} & authors)
          score = 2 * int(authored or bool(hits.intersection(peer["artifact_versions"]))) + sum(w in terms for w in query.split())
          if score or not query.strip():
            peers.append((score, peer))
        ranked = sorted(peers, key=lambda pair: (pair[0], pair[1]["last_activity_at"]), reverse=True)
        result["peers"] = [{**{k:v for k,v in peer.items() if k != "session_id"}, "target_session":peer["session_id"]}
                           for _, peer in ranked[:5]]
        result["availability"] = "Last observed consultation activity; registration is opt-in, liveness is unknown"
      return result
    if action == "configure":
      task = key(data["task_id"])
      if not (am / "tasks" / (task + ".json")).is_file():
        raise ValueError("Unknown am task")
      if type(data.get("enabled")) is not bool:
        raise ValueError("Explicit enabled boolean required")
      policy = load(root / ("policy-" + task + ".json"), {"used": 0})
      policy.update(enabled=data["enabled"])
      save(root / ("policy-" + task + ".json"), policy)
      return policy
    if action in {"ask", "consult"}:
      task = key(data["task_id"])
      sender = key(data["session_id"])
      target = key(data["target_session"])
      question = data.get("question")
      if sender == target or data.get("parent_request") or not isinstance(question, str) or not 1 <= len(question) <= 2000:
        raise ValueError("One bounded question to one other session; forwarding prohibited")
      managed = action == "consult"
      project = key(data["project"]) if managed else None
      refs = data.get("artifact_versions", {})
      fields = [task, sender, target, question, refs]
      if managed:
        fields += ["consult", project]
      signature = json.dumps(fields, sort_keys=True)
      ident = hashlib.sha256(signature.encode()).hexdigest()
      path = root / ("request-" + ident + ".json")
      old = load(path)
      if old:
        if ident not in index["requests"]:
          index["requests"].append(ident)
          save(root / "index.json", index)
        return old
      if managed:
        peer = index.get("peers", {}).get(target)
        if not peer or peer["project"] != project:
          raise ValueError("Recipient has no consultation offer in this project; discover again")
        refs = versions(root, project, refs)
      policy = load(root / ("policy-" + task + ".json"), {})
      same_reservation = managed and policy.get("reserved_consult") == ident
      if not policy.get("enabled") or (policy.get("used", 0) >= 1 and not same_reservation):
        raise ValueError("Question budget disabled or exhausted (one per am task)")
      if ident not in index["requests"] and len(index["requests"]) >= 1000:
        raise ValueError("Request index limit reached")
      if not same_reservation:
        policy["used"] = policy.get("used", 0) + 1
        if managed:
          policy["reserved_consult"] = ident
        save(root / ("policy-" + task + ".json"), policy)
      record = {
        "id": ident, "task_id": task, "session_id": sender, "target_session": target,
        "question": question, "status": "queued", "reply": None, "created_at": time.time(),
        "limits": {"reply_chars": 2000, "forwarding": False, "automatic_execution": False},
      }
      if managed:
        record.update(project=project, artifact_versions=refs, target_host=peer["host"], consultation=True)
        if sender in index.get("peers", {}):
          index["peers"][sender]["last_activity_at"] = record["created_at"]
        enqueue_notice(root, target, ident, "question")
      if not managed:
        save(path, record)
      if ident not in index["requests"]:
        index["requests"].append(ident)
        save(root / "index.json", index)
      if managed:
        save(path, record)
      return record
    if action in {"inbox", "reply"}:
      session = key(data["session_id"])
      if action == "inbox":
        rows = [load(root / ("request-" + ident + ".json")) for ident in index["requests"]]
        return {"requests": [r for r in rows if r and (r["target_session"] == session or r["session_id"] == session)][-10:]}
      ident = key(data["id"])
      path = root / ("request-" + ident + ".json")
      r = load(path)
      if not r or r["target_session"] != session:
        raise ValueError("Request belongs to another recipient")
      if r.get("consultation") and os.environ.get("DELEGATE_WORKER"):
        raise ValueError("Peer consultation is a parent-session operation")
      reply = data.get("reply")
      if not isinstance(reply, str) or not 1 <= len(reply) <= 2000:
        raise ValueError("Reply must be 1..2000 characters")
      if r["status"] == "answered":
        if r["reply"] != reply:
          raise ValueError("Conflicting duplicate reply")
        return r
      if r.get("consultation"):
        if session in index.get("peers", {}):
          index["peers"][session]["last_activity_at"] = time.time()
          save(root / "index.json", index)
        enqueue_notice(root, r["session_id"], ident, "answer")
      r.update(status="answered", reply=reply, answered_at=time.time())
      save(path, r)
      if r.get("consultation"):
        dismiss_notice(root, session, ident, "question")
      return r
    if action == "watch":
      ident = key(data["id"])
      task = key(data["task_id"])
      session = key(data["session_id"])
      if not (am / "tasks" / (task + ".json")).is_file():
        raise ValueError("Unknown am task")
      manifest = str(Path(data["manifest"]).expanduser().absolute())
      record = {"id": ident, "task_id": task, "session_id": session, "manifest": manifest,
                "status": "waiting", "acknowledged": False}
      path = root / ("watch-" + ident + ".json")
      old = load(path)
      if old:
        if any(old[k] != record[k] for k in ("task_id", "session_id", "manifest")):
          raise ValueError("Watch identity conflict")
        return old
      if len(index["watches"]) >= 1000:
        raise ValueError("Watch index limit reached")
      save(path, record)
      index["watches"].append(ident)
      save(root / "index.json", index)
      return record
    if action in {"poll", "ack"}:
      ident = key(data["id"])
      path = root / ("watch-" + ident + ".json")
      r = load(path)
      if not r or r["session_id"] != data["session_id"]:
        raise ValueError("Watch belongs to another session")
      if action == "ack":
        if r["status"] == "waiting":
          raise ValueError("No completion event to acknowledge")
        if r["acknowledged"]:
          return r
        r["acknowledged"] = True
      elif r["status"] == "waiting":
        try:
          receipt = load(Path(r["manifest"]))
          if receipt and receipt.get("status") in {"completed", "failed"}:
            r.update(status=receipt["status"], event_id="watch-" + ident,
                     evidence=str(receipt.get("evidence", ""))[:2000], finished_at=time.time())
        except (OSError, ValueError, AttributeError):
          return {**r, "receipt_error": True}
        if r["status"] == "waiting":
          return r
      else:
        return r
      save(path, r)
      return r
    if action == "stage":
      ident = key(data["id"])
      task = key(data["task_id"])
      if not (am / "tasks" / (task + ".json")).is_file():
        raise ValueError("Unknown am task")
      deps = data.get("requires", [])
      if not isinstance(deps, list) or len(deps) > 16:
        raise ValueError("Bounded stage dependencies required")
      for dep in deps:
        r = load(root / ("stage-" + key(dep) + ".json"))
        if not r or r["task_id"] != task or not stage_valid(root, r):
          raise ValueError("Dependency missing or changed; do not repeat side effects blindly")
      path = root / ("stage-" + ident + ".json")
      old = load(path)
      if old:
        raise ValueError("Stage already recorded; inspect/revalidate rather than replay")
      record = {
        "id": ident, "task_id": task, "files": fingerprints(data["files"]),
        "evidence": str(data.get("evidence", ""))[:2000], "requires": deps,
      }
      if not record["evidence"]:
        raise ValueError("Evidence required")
      save(path, record)
      return record
    if action == "stage-check":
      r = load(root / ("stage-" + key(data["id"]) + ".json"))
      if not r:
        raise ValueError("Unknown stage")
      return {
        "freshness": "unchanged" if stage_valid(root, r) else "stale",
        "stage": r,
        "scope": "Recorded evidence only; not proof a remote side effect did not occur",
      }
    raise ValueError("Unknown work action")

if __name__ == "__main__":
  # Isolated fast path used by Delegate hooks; CLI request/response stays coordinate-only.
  import sys
  if len(sys.argv) != 4 or sys.argv[1] != "--parent-notice":
    sys.exit("usage: am_work.py --parent-notice STORE SESSION_ID")
  store = Path(sys.argv[2])
  if not (store / "config.json").is_file():
    sys.exit("AM store unavailable")
  print(json.dumps(try_parent_notice(store, sys.argv[3])))
