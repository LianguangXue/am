"""Read-only local overview independent of am task bindings."""
from contextlib import redirect_stderr, redirect_stdout
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import Mock, patch
import hashlib
import time

API=runpy.run_path(str(Path(__file__).resolve().parents[1]/'bin/am'))

class OverviewTests(unittest.TestCase):
  def test_wait_observations_and_prejob_rejections_have_separate_coverage(self):
    with tempfile.TemporaryDirectory() as d:
      root = Path(d)
      now = time.time()
      (root/"task-index.json").write_text('["t"]')
      (root/"task-t.json").write_text('{"id":"t","session_id":"s","jobs":["j","legacy"]}')
      for jid in ("j", "legacy"):
        row = {"id": jid, "task_id": "t", "session_id": "s", "created_at": now-10, "status": "running"}
        if jid == "j":
          row.update(parent_polls={"status": 2, "result": 3, "during_native_wait": 4},
                     wait_meter={"finished": 3, "noncached_tokens": 0, "noncached_tokens_windows": 1})
        (root/("job-"+jid+".json")).write_text(json.dumps(row))
      (root/"dispatch-rejections.json").write_text(json.dumps({"events":[[now-86400*9,"validation"],[now,"wait_capacity"]]}))
      report = API["_delegate_analytics"](root, now)
      self.assertEqual(report["prejob_rejections"]["counts"], {"validation":0,"replan":0,"wait_capacity":1})
      t = report["totals"]
      self.assertEqual(t["attempts"], 2)
      self.assertEqual(t["parent_polls"]["observed_jobs"], 1)
      self.assertEqual(t["parent_polls"]["during_native_wait"], 4)
      self.assertEqual(t["wait_meter"]["noncached_tokens"], 0)
      self.assertIsNone(t["wait_meter"]["model_calls"])

  def test_unbound_jobs_visible_without_result_or_prompt_exposure(self):
    with tempfile.TemporaryDirectory() as d:
      root=Path(d)
      (root/'task-index.json').write_text('["t"]')
      (root/'task-t.json').write_text('{"id":"t","session_id":"parent","jobs":["j"]}')
      record={'id':'j','task_id':'t','session_id':'parent','status':'completed','thread_id':'thread',
              'delegate_version':'0.28.1','task':'PRIVATE_PROMPT','result':'PRIVATE_RESULT','codex_session':{'status':'archived'}}
      path=root/'job-j.json';path.write_text(json.dumps(record));before=path.read_bytes()
      result=API['delegate_overview']({'delegate_state_dir':d})
      self.assertEqual(result['jobs'][0]['conversation'],'archived')
      self.assertEqual(result['jobs'][0]['delegate_version'],'0.28.1')
      self.assertEqual(result['jobs'][0]['session_id'],'parent')
      self.assertNotIn('PRIVATE_',json.dumps(result))
      self.assertEqual(before,path.read_bytes())
      record.update(cli_session="agy-native-session", subject_verdict="needs-work", review="accepted",
                    wait_checkpoint={"recorded_at":100,"note":"resume stage 2"},
                    last_wait_artifact={"file":"stage.manifest","saved_path":"PRIVATE_PATH"},
                    computation_progress={"status":"reported","completed":2,"total":7,"observed_at":100},
                    worker_wait_total_seconds=21)
      path.write_text(json.dumps(record))
      API["DELEGATE_VIEW_CACHE"].clear()
      API["DELEGATE_RECORD_CACHE"].clear()
      overview=API["delegate_overview"]({"delegate_state_dir":d})
      self.assertEqual(overview["errors"],0)
      row=overview["jobs"][0]
      self.assertEqual((row["conversation"],row["subject_verdict"],row["native_wait_seconds"]),("unknown","needs-work",21))
      self.assertEqual((row["checkpoint_file"],row["computation_progress"]["completed"]),("stage.manifest",2))
      self.assertNotIn("PRIVATE_",json.dumps(overview))
      record["agy_session"]={"status":"archived","archive_path":"PRIVATE_PATH"}
      path.write_text(json.dumps(record))
      API["DELEGATE_VIEW_CACHE"].clear()
      API["DELEGATE_RECORD_CACHE"].clear()
      readback=API["delegate_overview"]({"delegate_state_dir":d})
      self.assertEqual(readback["jobs"][0]["conversation"],"archived")
      self.assertNotIn("PRIVATE_",json.dumps(readback))
  def test_durable_queue_is_active_before_worker_claim(self):
    with tempfile.TemporaryDirectory() as d:
      root=Path(d)
      (root/"task-index.json").write_text('["t"]')
      (root/"task-t.json").write_text('{"id":"t","session_id":"parent","jobs":["j"]}')
      (root/"job-j.json").write_text(json.dumps({"id":"j","task_id":"t","session_id":"parent","status":"scheduled",
        "schedule":{"logical_id":"ltest","attempt":2,"ticket":"PRIVATE_TICKET"}}))
      result=API["delegate_overview"]({"delegate_state_dir":d})
      self.assertEqual(result["jobs"][0]["logical_task_id"],"ltest")
      self.assertEqual(result["jobs"][0]["attempt_number"],2)
      self.assertNotIn("PRIVATE_TICKET",json.dumps(result))
      self.assertEqual(result["counts"]["uncollected"],0)
      self.assertEqual(result["counts"]["scheduled"],1)

  def test_bounded_and_corrupt_entries_stay_readable(self):
    with tempfile.TemporaryDirectory() as d:
      root=Path(d);ids=['j'+str(i) for i in range(120)]
      (root/'task-index.json').write_text('["../../escape","t"]')
      (root/'task-t.json').write_text(json.dumps({'id':'t','session_id':'parent','jobs':ids}))
      for jid in ids:(root/('job-'+jid+'.json')).write_text(json.dumps({'id':jid,'task_id':'t','session_id':'parent','status':'running'}))
      result=API['delegate_overview']({'delegate_state_dir':d})
      self.assertEqual(len(result['jobs']),100)
    with tempfile.TemporaryDirectory() as d:
      root=Path(d);(root/'task-index.json').write_text('broken')
      self.assertEqual(API['delegate_overview']({'delegate_state_dir':d})['errors'],1)
  def test_fifo_and_mismatched_ownership_are_rejected(self):
    with tempfile.TemporaryDirectory() as d:
      root=Path(d);os.mkfifo(root/'task-index.json')
      self.assertEqual(API['delegate_overview']({'delegate_state_dir':d})['errors'],1)
    with tempfile.TemporaryDirectory() as d:
      root=Path(d);(root/'task-index.json').write_text('["t"]')
      (root/'task-t.json').write_text('{"id":"t","session_id":"parent","jobs":["j"]}')
      (root/'job-j.json').write_text('{"id":"j","session_id":"other","task_id":"t"}')
      r=API['delegate_overview']({'delegate_state_dir':d})
      self.assertEqual(r['jobs'],[])
      self.assertEqual(r['errors'],1)
  def test_empty_view_remains_visible(self):
    with tempfile.TemporaryDirectory() as d:
      self.assertIn('note',API['delegate_overview']({'delegate_state_dir':d}))
    html=API['dashboard_html']({})
    self.assertIn('Delegate 子任务',html)
    self.assertIn('尚未关联delegate交接记录',html)

  def test_active_job_outside_recent_task_window_is_not_lost(self):
    with tempfile.TemporaryDirectory() as d:
      root=Path(d);ids=['t'+str(i) for i in range(60)]
      (root/'task-index.json').write_text(json.dumps(ids))
      for tid in ids:
        (root/('task-'+tid+'.json')).write_text(json.dumps({'id':tid,'session_id':'parent','jobs':[]}))
      (root/'task-t0.json').write_text(json.dumps({'id':'t0','session_id':'parent','jobs':['live']}))
      (root/'job-live.json').write_text(json.dumps({'id':'live','task_id':'t0','session_id':'parent','status':'running'}))
      (root/'active.json').write_text('["live"]')
      result=API['delegate_overview']({'delegate_state_dir':d})
      self.assertEqual(result['jobs'][0]['id'],'live')
      self.assertEqual(result['counts']['active'],1)
      self.assertEqual(result['inference_calls'],0)

  def test_active_updates_refresh_without_mutation_or_prompt_exposure(self):
    with tempfile.TemporaryDirectory() as d:
      root=Path(d)
      (root/'task-index.json').write_text('["t"]')
      (root/'task-t.json').write_text('{"id":"t","session_id":"parent","jobs":["j"]}')
      job={'id':'j','task_id':'t','session_id':'parent','status':'running','phase':'preparing-worktree',
        'provider':{'kind':'codex','api_key':'PRIVATE_KEY'},'task':'PRIVATE_PROMPT','result':'PRIVATE_RESULT',
        'heartbeat':99,'created_at':90,'worker_wait':{'state':'waiting','path':'PRIVATE_PATH'},
        'usage':{'total':{'inputTokens':999999,'outputTokens':100}},
        'usage_delta':{'inputTokens':100,'outputTokens':5,'cachedInputTokens':90}}
      path=root/'job-j.json';path.write_text(json.dumps(job))
      with patch.object(time,'time',return_value=100):first=API['delegate_overview']({'delegate_state_dir':d})
      self.assertEqual(first['jobs'][0]['observed_tokens'],105)
      self.assertTrue(first['jobs'][0]['waiting'])
      self.assertNotIn('PRIVATE_',json.dumps(first))
      job.update(status='completed',phase='executing',finished_at=101,worker_wait={'state':'file_exists'})
      path.write_text(json.dumps(job));before=path.read_bytes()
      with patch.object(time,'time',return_value=103):second=API['delegate_overview']({'delegate_state_dir':d})
      self.assertEqual(second['counts']['active'],0)
      self.assertEqual(second['jobs'][0]['status'],'completed')
      self.assertEqual(path.read_bytes(),before)

  def test_other_host_identity_is_unknown_instead_of_reported_dead(self):
    with tempfile.TemporaryDirectory() as d:
      root=Path(d)
      (root/'task-index.json').write_text('["t"]')
      (root/'task-t.json').write_text('{"id":"t","session_id":"parent","jobs":["j"]}')
      (root/'job-j.json').write_text(json.dumps({'id':'j','task_id':'t','session_id':'parent','status':'running',
        'worker_identity':{'pid':os.getpid(),'start':'0','boot':'another-host'},'heartbeat':time.time()}))
      result=API['delegate_overview']({'delegate_state_dir':d})
      self.assertIsNone(result['jobs'][0]['worker_alive'])
      self.assertEqual(result['jobs'][0]['warnings'],[])

  def test_native_parent_hash_and_rollout_identity_mapping(self):
    sid='01a17307-324d-7183-85cf-a06344dbbb27'
    rows=API['dashboard_session_ids']({'agent':'codex','session':'rollout-2026-11-10T12-00-00-'+sid})
    self.assertEqual(rows,[sid,'codex-'+hashlib.sha256(sid.encode()).hexdigest()[:32]])
    self.assertEqual(API['dashboard_session_ids']({'agent':'claude-code','session':sid}),[sid])
    native='custom-prefix-'+sid
    self.assertEqual(API['dashboard_session_ids']({'agent':'dsh','session':native}),
                     [native,'dsh-'+hashlib.sha256(native.encode()).hexdigest()[:32]])

  def test_nonfinite_fields_cannot_break_browser_json(self):
    with tempfile.TemporaryDirectory() as d:
      root=Path(d)
      (root/'task-index.json').write_text('["t"]')
      (root/'task-t.json').write_text('{"id":"t","session_id":"parent","jobs":["j"]}')
      (root/'job-j.json').write_text(json.dumps({'id':'j','task_id':'t','session_id':'parent','status':'running',
        'created_at':float('inf'),'collected_at':float('nan'),'heartbeat':10**1000,
        'provider':{'kind':'claude'},'usage':{'input_tokens':float('inf'),'output_tokens':2,'cache_read_input_tokens':float('nan')}}))
      result=API['delegate_overview']({'delegate_state_dir':d})
      self.assertEqual(len(result['jobs']),1)
      self.assertIsNone(result['jobs'][0]['observed_tokens'])
      self.assertIsNone(result['jobs'][0]['created_at'])
      json.dumps(result,allow_nan=False)

  def test_error_previews_redact_labeled_credentials(self):
    with tempfile.TemporaryDirectory() as d:
      root=Path(d)
      (root/'task-index.json').write_text('["t"]')
      (root/'task-t.json').write_text('{"id":"t","session_id":"parent","jobs":["j"]}')
      (root/'job-j.json').write_text(json.dumps({'id':'j','task_id':'t','session_id':'parent','status':'failed',
        'error':{'ANTHROPIC_AUTH_TOKEN':'PRIVATE_TOKEN','password':'prefix"SUFFIX_PRIVATE\nMORE_PRIVATE',
                 'nested':[{'refresh_token':'PRIVATE_REFRESH'}],'message':'failed safely'}}))
      result=API['delegate_overview']({'delegate_state_dir':d})
      self.assertNotIn('PRIVATE',json.dumps(result))
      self.assertIn('failed safely',result['jobs'][0]['error'])

  def test_freeform_error_redaction_does_not_stop_at_escaped_quote(self):
    with tempfile.TemporaryDirectory() as d:
      root=Path(d)
      (root/'task-index.json').write_text('["t"]')
      (root/'task-t.json').write_text('{"id":"t","session_id":"parent","jobs":["j"]}')
      (root/'job-j.json').write_text(json.dumps({'id':'j','task_id':'t','session_id':'parent','status':'failed',
        'error':'request failed; password="prefix\\"SUFFIX_PRIVATE\nMORE_PRIVATE"'}))
      result=API['delegate_overview']({'delegate_state_dir':d})
      self.assertNotIn('PRIVATE',json.dumps(result))
      self.assertIn('request failed',result['jobs'][0]['error'])

  def test_light_theme_structured_task_and_monitoring_projections(self):
    html=API['dashboard_html']({'project':'light-demo'})
    self.assertIn('AM 任务中心',html)
    self.assertIn('--bg:#f4f6f9',html)
    self.assertNotIn('--bg:#090b0f',html)
    self.assertIn('按父任务分组',html)
    copy_idx=html.index('async function copy(text){')
    self.assertGreater(html.index('\nfunction matches(',copy_idx),copy_idx)

    with tempfile.TemporaryDirectory() as d:
      root=Path(d)
      (root/'task-index.json').write_text('["t"]')
      (root/'task-t.json').write_text(json.dumps({
        'id':'t','session_id':'parent','label':'SECRET_LABEL password=abc',
        'am_task_id':'am-t1','category':'research','complexity':'complex',
        'detached_controller':{'id':'loop1'},'jobs':['j'],
      }))
      (root/'job-j.json').write_text(json.dumps({
        'id':'j','task_id':'t','session_id':'parent','status':'running',
        'provider_name':'codex','model':'gpt-6.1-sol','effort':'high',
        'permissions':'network-shell','loop_id':'loop1','timeout_seconds':600,
        'execution_deadline':time.time()+30,'execution_environment':{
          'profile':'network','sandbox_mode':'workspaceWrite','network_access':True,
          'writable_roots':['/mnt/shared'],'preflight':{'status':'passed'},
        },
        'permission_denials':[{'tool':'Edit'}],
      }))
      (root/'claude-usage.json').write_text(json.dumps({
        'status':'known','observed_at':time.time(),'ttl_seconds':120,
        'source':'Claude CLI /usage','data':{'five_hour':{'used_percentage':25.0,'reset_description':'Nov 22'}},
      }))
      (root/'config.json').write_text(json.dumps({
        'default_mode':'auto','max_concurrency':4,'quota_reserve_percent':5,
        'providers':{'codex':{'enabled':True,'command':'codex'},'bad':{'enabled':False}},
        'agents':{'codex-builder':{'enabled':True,'provider':'codex','workspace':'worktree'}},
      }))
      (root/'loop-loop1.json').write_text(json.dumps({
        'id':'loop1','mode':'persistent','status':'running','cycle':2,'max_cycles':5,
        'token_budget':50000,'updated_at':time.time(),'current_job':'j',
        'task_id':'td','note':'SECRET password=hide_me','run_spec':{'task':'PRIVATE_PROMPT'},
      }))
      ov=API['delegate_overview']({'delegate_state_dir':d})
      self.assertEqual(ov['errors'],0)
      self.assertEqual(ov['jobs'][0]['am_task_id'],'am-t1')
      self.assertEqual(ov['jobs'][0]['writable_roots_count'],1)
      self.assertEqual(ov['jobs'][0]['permission_denials_count'],1)
      self.assertTrue(any('超时' in w for w in ov['jobs'][0]['warnings']))
      self.assertEqual(ov['quota']['windows']['five_hour']['remaining_percentage'],75.0)
      self.assertEqual(ov['delegate_config']['default_mode'],'auto')
      self.assertEqual(ov['by_provider'][0]['provider'],'codex')
      self.assertEqual(ov['loops'][0]['cycle'],2)
      serialized=json.dumps(ov,allow_nan=False)
      self.assertNotIn('hide_me',serialized)
      self.assertNotIn('PRIVATE_PROMPT',serialized)

    with tempfile.TemporaryDirectory() as d:
      am=Path(d)/'.agents'
      for sub in ('tasks','leases','journal','briefs','work'):
        (am/sub).mkdir(parents=True,exist_ok=True)
      cfg={'project':'mon-test','lease_minutes':45,'brief_tokens':800}
      (am/'config.json').write_text(json.dumps(cfg))
      (am/'tasks'/'t1.json').write_text(json.dumps({
        'id':'t1','title':'Organize tasks','status':'claimed','owner':'codex',
        'accept':'tests pass','next':'pytest -q','updated':API['iso'](API['now']()),
      }))
      (am/'leases'/'t1.json').write_text(json.dumps({
        'task':'t1','agent':'codex','session':'s-exp',
        'expires':(API['now']()-API['timedelta'](minutes=10)).isoformat(),
      }))
      API['append_event'](am,{'ts':API['iso'](API['now']()),'agent':'codex','type':'goal','summary':'Global goal'})
      API['append_event'](am,{'ts':API['iso'](API['now']()),'agent':'codex','task':'t1',
                               'type':'decision','summary':'Use light palette token=PRIVATE_TOK'})
      (am/'work'/'index.json').write_text(json.dumps({'artifacts':['a1'],'requests':['r1'],'watches':['w1']}))
      (am/'work'/'watch-w1.json').write_text(json.dumps({
        'id':'w1','task_id':'t1','status':'waiting','acknowledged':False,
      }))
      (am/'work'/'request-r1.json').write_text(json.dumps({'id':'r1','status':'queued','question':'PRIVATE_Q'}))
      (am/'tail').mkdir(exist_ok=True)
      (am/'tail'/'codex.jsonl').write_text(json.dumps({
        'agent':'codex','session':'s1','kind':'cmd',
        'text':'pytest token=TOPSECRET','ts':API['iso'](API['now']()),
      })+'\n')
      (am/'.watch.json').write_text(json.dumps({'last_scan':API['iso'](API['now']()),'files':{'/x':{'offset':1}}}))
      with patch.dict(os.environ,{'HOME':d,'CLAUDE_CONFIG_DIR':d,'CODEX_HOME':d,'DSH_HOME':d}):
        API['DASHBOARD_CACHE']['payload']=None
        API['DASHBOARD_CACHE']['scanned']=time.time()
        payload=API['state_payload'](am,cfg,ttl=0.0)
      self.assertEqual(payload['goal']['summary'],'Global goal')
      self.assertTrue(payload['tasks'][0]['lease_expired'])
      self.assertEqual(len(payload['tasks'][0]['decisions']),1)
      self.assertEqual(payload['monitor']['watch']['tracked_files'],1)
      self.assertEqual(len(payload['monitor']['tail']),1)
      self.assertEqual(payload['monitor']['work_protocol']['artifacts_count'],1)
      self.assertEqual(payload['monitor']['work_protocol']['questions_pending'],1)
      serialized_state=json.dumps(payload)
      self.assertNotIn('PRIVATE_TOK',serialized_state)
      self.assertNotIn('PRIVATE_Q',serialized_state)
      self.assertNotIn('TOPSECRET',serialized_state)

  def test_antigravity_sessions_subagents_tail_and_delegate_linking(self) -> None:
    """Discover Antigravity transcripts, exclude subagents, tail tool calls, and match delegate hashes."""
    import sqlite3
    with tempfile.TemporaryDirectory() as d:
      root = Path(d) / 'proj'
      root.mkdir()
      am = root / '.agents'
      for sub in ('tasks', 'leases', 'journal', 'briefs'):
        (am / sub).mkdir(parents=True, exist_ok=True)
      cfg = {'project': 'agy-test', 'lease_minutes': 45, 'brief_tokens': 800}
      (am / 'config.json').write_text(json.dumps(cfg))

      agy_root = Path(d) / 'agy'
      main_id = '42892a9b-bb72-4cb0-ad18-52a6a6a827d6'
      sub_id = '556e0427-9fb0-4d76-a726-97df34c6a798'
      main_log = agy_root / 'brain' / main_id / '.system_generated' / 'logs' / 'transcript.jsonl'
      sub_log = agy_root / 'brain' / sub_id / '.system_generated' / 'logs' / 'transcript.jsonl'
      main_log.parent.mkdir(parents=True, exist_ok=True)
      sub_log.parent.mkdir(parents=True, exist_ok=True)

      steps = [
        {
          'step_index': 0, 'source': 'USER_EXPLICIT', 'type': 'USER_INPUT', 'status': 'DONE',
          'created_at': '2026-11-21T15:00:00Z',
          'content': (
            '<USER_REQUEST>\nEnable Antigravity delegation\n</USER_REQUEST>\n'
            '<ADDITIONAL_METADATA>\nIgnore noisy metadata\n</ADDITIONAL_METADATA>'
          ),
        },
        {
          'step_index': 1, 'source': 'MODEL', 'type': 'PLANNER_RESPONSE', 'status': 'DONE',
          'created_at': '2026-11-21T15:01:00Z',
          'content': 'Wired Antigravity host adapter and updated AM dashboard views cleanly.',
          'tool_calls': [{'id': 'tc1', 'name': 'run_command', 'args': {'CommandLine': 'pytest tests/'}}],
        },
      ]
      main_log.write_text('\n'.join(json.dumps(s) for s in steps) + '\n', encoding='utf-8')
      sub_log.write_text(json.dumps({
        'step_index': 0, 'source': 'SYSTEM', 'type': 'SYSTEM_MESSAGE',
        'content': 'Subagent internal prompt',
      }) + '\n', encoding='utf-8')

      db_path = agy_root / 'conversation_summaries.db'
      conn = sqlite3.connect(str(db_path))
      conn.execute(
        'CREATE TABLE conversation_summaries ('
        'conversation_id TEXT PRIMARY KEY, title TEXT, workspace_uris TEXT, '
        'parent_conversation_id TEXT, nesting_depth INTEGER, status TEXT, agent_name TEXT, last_modified_time TEXT)'
      )
      conn.executemany(
        'INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
        [(f'old-{i}', '', '[]', '', 0, 'IDLE', '', '2026-01-01') for i in range(2000)],
      )
      conn.execute(
        'INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
        (main_id, 'AGY Feature', json.dumps([root.resolve().as_uri()]), '', 0, 'IDLE', '', '2026-11-21'),
      )
      conn.execute(
        'INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
        (sub_id, '', json.dumps([root.resolve().as_uri()]), main_id, 1, 'IDLE', 'research', '2026-11-21'),
      )
      nested_id = '7069e68b-6340-47c0-9ee7-e09adab80509'
      conn.execute(
        'INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
        (nested_id, '', json.dumps([root.resolve().as_uri()]), sub_id, 2, 'IDLE', 'research', '2026-11-21'),
      )
      conn.commit()
      conn.close()

      delegate_root = Path(d) / 'delegate'
      delegate_root.mkdir()
      cfg['delegate_state_dir'] = str(delegate_root)
      nested_sid = 'antigravity-' + hashlib.sha256(nested_id.encode()).hexdigest()[:32]
      (delegate_root / 'task-index.json').write_text('["t-nested"]')
      (delegate_root / 'task-t-nested.json').write_text(json.dumps({
        'id': 't-nested', 'session_id': nested_sid, 'jobs': ['j-nested'],
      }))
      (delegate_root / 'job-j-nested.json').write_text(json.dumps({
        'id': 'j-nested', 'task_id': 't-nested', 'session_id': nested_sid, 'status': 'completed',
      }))
      (delegate_root / f'session-{nested_sid}.json').write_text('{"host_kind":"antigravity"}')

      (am / 'leases' / 't-agy.json').write_text(json.dumps({
        'task': 't-agy', 'agent': 'antigravity', 'session': '42892a9b',
        'expires': (API['now']() + API['timedelta'](minutes=30)).isoformat(),
      }))

      env = {
        'HOME': d, 'CLAUDE_CONFIG_DIR': d, 'CODEX_HOME': d, 'DSH_HOME': d,
        'ANTIGRAVITY_APP_DATA_DIR': str(agy_root),
      }
      with patch.dict(os.environ, env):
        API['DIGEST_CACHE'].clear()
        API['_GLOB_CACHE'].clear()
        API['_AGY_SUMMARY_CACHE'].clear()
        API['transcript_cwd'].cache_clear()
        API['DASHBOARD_CACHE']['payload'] = None
        API['DASHBOARD_CACHE']['scanned'] = 0.0
        rows = API['recent_sessions'](am, days=7.0, limit=10)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['agent'], 'antigravity')
        self.assertEqual(rows[0]['short'], '42892a9b')
        self.assertEqual(rows[0]['title'], 'AGY Feature')
        self.assertEqual(rows[0]['intent'], 'Enable Antigravity delegation')
        self.assertIn('Wired Antigravity host adapter', rows[0]['progress'])
        self.assertEqual(rows[0]['action'], 'pytest tests/')

        lease = API['read_lease'](am, 't-agy')
        self.assertIsNotNone(lease['last_seen_min'])
        mapped = API['dashboard_session_ids']({'agent': 'antigravity', 'session': main_id})
        self.assertEqual(mapped, [main_id, 'antigravity-' + hashlib.sha256(main_id.encode()).hexdigest()[:32]])
        payload = API['state_payload'](am, cfg, ttl=0.0)
        self.assertEqual(payload['monitor']['agent_sessions'][0]['agent'], 'antigravity')
        self.assertEqual(len(payload['sessions']), 1)
        self.assertIn(nested_sid, payload['sessions'][0]['delegate_session_ids'])
        child_sid = 'antigravity-' + hashlib.sha256(sub_id.encode()).hexdigest()[:32]
        self.assertIn(child_sid, payload['sessions'][0]['delegate_session_ids'])
        self.assertEqual(payload['delegate_overview']['jobs'][0]['session_id'], nested_sid)
        tail = API['load_tail'](am, limit=10)
        self.assertEqual(len(tail), 1)
        self.assertEqual(tail[0]['agent'], 'antigravity')
        self.assertEqual(tail[0]['session'], main_id)
        html = API['dashboard_html']({'project': 'agy-test'})
        self.assertIn('antigravity · 反重力', html)

class AnalyticsTests(unittest.TestCase):
  def test_seven_day_cohort_and_attribution(self) -> None:
    stamp = 1_800_000_000
    cutoff = stamp - 7 * 86400
    with tempfile.TemporaryDirectory() as d:
      root = Path(d)

      def write(name: str, value: object) -> None:
        (root / (name + '.json')).write_text(json.dumps(value))

      def job(task: str, jid: str, item: str, created: int, **fields: object) -> None:
        write('job-' + jid, {
          'id': jid, 'task_id': task, 'session_id': 'host-' + task, 'work_item': item,
          'provider_name': 'codex', 'provider': {'kind': 'codex'}, 'model': 'sol', 'effort': 'high',
          'status': 'completed', 'created_at': created, 'finished_at': created + 10, **fields,
        })

      empty = [f'empty-{i}' for i in range(45)]
      write('task-index', ['old', *empty, 'now', 'legacy'])
      for tid in empty:
        write('task-' + tid, {'id': tid, 'session_id': 'host-' + tid, 'jobs': []})
      write('task-old', {'id': 'old', 'session_id': 'host-old', 'jobs': ['old', 'retry', 'retry-claude']})
      write('task-now', {'id': 'now', 'session_id': 'host-now', 'jobs': [
        'infrastructure', 'first-pass', 'subject', 'pending', 'preflight-only',
      ]})
      write('task-legacy', {'id': 'legacy', 'session_id': 'host-legacy', 'jobs': ['legacy-review', 'unidentified']})
      write('task-evicted', {'id': 'evicted', 'session_id': 'host-evicted', 'jobs': ['active-evicted']})
      write('active', ['pending', 'pending', 'active-evicted'])
      write('session-host-old', {'host_kind': 'dsh'})
      write('session-host-now', {'host_kind': 'claude'})
      write('session-host-legacy', {})

      job('old', 'old', 'shared', cutoff - 1, review='accepted',
          usage_delta={'inputTokens': 999, 'outputTokens': 3})
      job('old', 'retry', 'shared', cutoff, review='needs-work', subject_verdict=None,
          review_gate=True, role={'workspace': 'read-only'}, agent='codex-reviewer',
          worker_wait_total_seconds=6, worker_wait={'state': 'file_exists', 'elapsed_seconds': 2},
          usage_delta={'inputTokens': 100, 'cachedInputTokens': 60, 'cacheWriteInputTokens': 5, 'outputTokens': 20})
      job('old', 'retry-claude', 'shared', stamp - 500, review='needs-work', subject_verdict='passed',
          provider_name='company', provider={'kind': 'anthropic'}, model='flash', effort='low',
          usage={'input_tokens': 11, 'cache_read_input_tokens': 3, 'cache_creation_input_tokens': 4, 'output_tokens': 7},
          worker_wait={'state': 'file_exists', 'elapsed_seconds': 2})
      job('now', 'infrastructure', 'shared', stamp - 400, status='failed',
          failure_kind='infrastructure', inference_state='not_started')
      job('now', 'first-pass', 'shared', stamp - 300, review='accepted',
          usage={'total': {'inputTokens': 900, 'outputTokens': 5}}, worker_wait_total_seconds=0)
      job('now', 'subject', 'separate', stamp - 200, review='accepted', subject_verdict='needs-work',
          usage_delta={'inputTokens': 1, 'cachedInputTokens': 2, 'outputTokens': 3})
      job('now', 'pending', 'waiting', stamp - 100, status='running', finished_at=None, review='pending',
          worker_wait_total_seconds=12, worker_wait={'state': 'waiting', 'started_at': stamp - 8})
      job('now', 'preflight-only', 'capacity', stamp - 90, status='failed',
          failure_kind='capacity', inference_state='not_started')
      job('legacy', 'legacy-review', 'review', stamp - 80, review='needs-work', review_gate=True,
          worker_wait={'state': 'waiting', 'started_at': stamp - 90})
      job('legacy', 'unidentified', '', stamp - 70)
      job('evicted', 'active-evicted', 'current', stamp - 20, status='running', finished_at=None,
          worker_wait={'state': 'waiting', 'started_at': stamp - 4})
      job('now', 'unindexed', 'unindexed', stamp - 10, review='accepted')

      before = {p.name: p.read_bytes() for p in root.iterdir()}
      with patch('os.scandir', side_effect=AssertionError('indexed analytics must not scan directories')), \
           patch('subprocess.Popen', side_effect=AssertionError('analytics must not launch processes')):
        result = API['_delegate_analytics'](root, stamp)
      self.assertEqual({p.name: p.read_bytes() for p in root.iterdir()}, before)
      self.assertEqual(result['window'], {'start': cutoff, 'end': stamp, 'basis': 'job.created_at',
                                          'bounds': 'inclusive'})
      self.assertEqual(result['coverage']['tasks_read'], 49)
      self.assertEqual(result['coverage']['jobs_read'], 11)
      self.assertEqual(result['coverage']['record_errors'], 0)
      self.assertEqual(result['inference_calls'], 0)
      totals = result['totals']
      self.assertEqual(sum(totals["route_origin"].values()),totals["attempts"])
      for group in result["groups"]:
        self.assertEqual(sum(group["route_origin"].values()),group["attempts"])
      self.assertEqual((totals['work_items'], totals['attempts'], totals['unknown_work_item_attempts']), (7, 10, 1))
      self.assertEqual(totals['first_pass'],
                       {'accepted': 2, 'needs_work': 0, 'blocked': 0, 'pending': 2, 'unknown': 1,
                        'outside_window': 1, 'no_worker_attempt': 1})
      self.assertEqual((totals['rework'], totals['infrastructure_failures'], totals['capacity_failures']), (1, 1, 1))
      self.assertEqual(totals['subject_verdicts'], {'passed': 1, 'needs-work': 1, 'blocked': 0, 'unknown': 8})
      self.assertEqual(totals['usage'], {'cached_tokens': 63, 'noncached_tokens': 82, 'observed': 2, 'unknown': 8})
      self.assertEqual(totals['wall_time'], {'seconds': 200, 'observed': 10, 'active': 2, 'unknown': 0})
      self.assertEqual(totals['native_wait'], {'seconds': 32, 'complete': 2, 'live': 1, 'partial': 2, 'unknown': 5})
      groups = {(g['parent_host'], g['provider'], g['model'], g['effort']): g for g in result['groups']}
      self.assertEqual(groups['dsh', 'codex', 'sol', 'high']['first_pass']['outside_window'], 1)
      self.assertEqual(groups['dsh', 'codex', 'sol', 'high']['rework'], 1)
      self.assertEqual(groups['dsh', 'company', 'flash', 'low']['work_items'], 1)
      self.assertEqual(groups['dsh', 'company', 'flash', 'low']['rework'], 0)
      self.assertEqual(groups['dsh', 'company', 'flash', 'low']['job_ids'], ['retry-claude'])
      self.assertEqual(groups['claude-code', 'codex', 'sol', 'high']['first_pass']['accepted'], 2)
      self.assertIn('legacy-review', groups['claude-code', 'codex', 'sol', 'high']['job_ids'])
      self.assertEqual(groups[None, 'codex', 'sol', 'high']['job_ids'], ['active-evicted'])
      self.assertEqual(groups[None, 'codex', 'sol', 'high']['rework'], 0)
      json.dumps(result, allow_nan=False)

  def test_history_gaps_and_cache_are_explicit(self) -> None:
    stamp = 1_800_000_000
    with tempfile.TemporaryDirectory() as d:
      root = Path(d)
      (root / 'task-index.json').write_text('["t","unreadable"]')
      (root / 'task-t.json').write_text('{"id":"t","session_id":"s","jobs":["not-read","stale","j"]}')
      (root / 'job-j.json').write_text(json.dumps({
        'id': 'j', 'task_id': 't', 'session_id': 's', 'status': 'completed',
        'work_item': 'a', 'created_at': stamp - 10, 'finished_at': stamp - 1, 'review': 'accepted',
        'worker_wait_total_seconds': 4, 'worker_wait': {'state': 'waiting', 'started_at': stamp - 8},
      }))
      (root / 'job-stale.json').write_text(json.dumps({
        'id': 'stale', 'task_id': 't', 'session_id': 's', 'status': 'completed', 'work_item': 'a',
      }))
      limits = API['DELEGATE_ANALYTICS_LIMITS']
      cfg = {'delegate_state_dir': d}
      with patch.dict(limits, jobs=2), patch('time.time', return_value=stamp) as clock:
        result = API['delegate_analytics'](cfg)
        self.assertEqual(result['coverage']['job_refs_omitted'], 1)
        self.assertEqual(result['coverage']['record_errors'], 1)
        self.assertEqual(result['coverage']['unplaced_jobs'], 1)
        self.assertEqual(result['coverage']['index']['active.json'], 'missing')
        self.assertEqual(result['totals']['first_pass']['unknown'], 1)
        self.assertEqual(result['totals']['first_pass']['accepted'], 0)
        self.assertEqual(result['totals']['native_wait'],
                         {'seconds': 4, 'complete': 0, 'live': 0, 'partial': 1, 'unknown': 0})
        (root / 'job-j.json').write_text('corrupt')
        clock.return_value += 59
        self.assertIs(API['delegate_analytics'](cfg), result)
        clock.return_value += 1
        refreshed = API['delegate_analytics'](cfg)
        self.assertEqual(refreshed['totals']['attempts'], 0)
        self.assertEqual(refreshed['coverage']['record_errors'], 2)

  def test_dispatch_origin_has_explicit_legacy_and_unknown_cases(self):
    origin = API["_delegate_route_origin"]
    base = {"agent":"r", "model":"m", "effort":"high"}
    self.assertEqual(origin(base), "unknown")
    self.assertEqual(origin({**base, "plan_id":None,"selection":None}), "fixed_pair")
    self.assertEqual(origin({**base, "selection":{"requested":{"effort":"auto"}}}), "role_auto")
    self.assertEqual(origin({**base, "plan_id":"p1"}), "cross_backend_plan")
    self.assertEqual(origin({**base, "route_origin":"role_auto"}), "role_auto")
    self.assertEqual(origin({**base, "selection":{"unexpected":1}}), "unknown")

  def test_large_parent_ledger_keeps_a_recent_execution_in_weekly_stats(self):
    with tempfile.TemporaryDirectory() as td:
      root=Path(td)
      stamp=time.time()
      (root/"task-index.json").write_text('["t"]')
      (root/"active.json").write_text('[]')
      (root/"task-t.json").write_text(json.dumps({"id":"t","session_id":"s","jobs":["j"],"history":"x"*2_200_000}))
      (root/"job-j.json").write_text(json.dumps({"id":"j","session_id":"s","task_id":"t","work_item":"recent",
                                                "status":"completed","created_at":stamp-10,"finished_at":stamp-2}))
      result=API["_delegate_analytics"](root,stamp)
      self.assertEqual(result["coverage"]["record_errors"],0)
      self.assertEqual(result["totals"]["attempts"],1)

  def test_analytics_retains_long_running_active_ref_and_marks_gaps(self):
    with tempfile.TemporaryDirectory() as td:
      root = Path(td)
      stamp = time.time()
      refs = ["active", "missing", "infra"]
      for name, obj in {
        "task-index": ["t"], "active": ["active"], "task-t": {"id":"t", "session_id":"s", "jobs":refs},
        "session-s": {"host_kind":"codex"},
        "job-active": {"id":"active", "session_id":"s", "task_id":"t", "work_item":"live",
                       "created_at":stamp-200, "status":"running"},
        "job-infra": {"id":"infra", "session_id":"s", "task_id":"t", "work_item":"retry",
                      "created_at":stamp-100, "status":"failed", "inference_state":"not_started"},
      }.items():
        (root / f"{name}.json").write_text(json.dumps(obj))
      with patch.dict(API["DELEGATE_ANALYTICS_LIMITS"], jobs_per_task=1):
        result = API["_delegate_analytics"](root, stamp)
      self.assertEqual(result["coverage"]["record_errors"], 0)
      self.assertEqual(result["coverage"]["job_refs_omitted"], 1)
      self.assertEqual(result["totals"]["wall_time"]["active"], 1)
      self.assertEqual(result["totals"]["first_pass"]["unknown"], 2)

  def test_fast_trial_preserves_initial_assignment_through_cross_route_rework(self):
    with tempfile.TemporaryDirectory() as td:
      root, stamp = Path(td), time.time()
      (root/"task-index.json").write_text('["t"]')
      (root/"active.json").write_text('[]')
      (root/"session-s.json").write_text('{"host_kind":"codex"}')
      base = dict(agent="codex-reviewer", provider="codex", model="terra", effort="low")
      fast = dict(agent="company-reviewer", provider="company", model="deepseek-flash", effort="low")
      rows = []
      for idx, (item, route, arm, review, messages) in enumerate((
          ("a",fast,"fast","needs-work",0), ("a",base,None,"accepted",2), ("a",base,None,"pending",8),
          ("b",base,"control","accepted",1), ("c",base,None,"accepted",0), ("d",base,"fast","accepted",3))):
        jid = "j" + str(idx)
        row = dict(id=jid, task_id="t", work_item=item, session_id="s", provider_name=route["provider"],
          agent=route["agent"], model=route["model"], effort=route["effort"], status="completed", review=review,
          subject_verdict=None, task_profile={"kind":"documentation"}, complexity="simple",
          messages=[{}]*messages, created_at=stamp-100+10*idx, finished_at=stamp-95+10*idx,
          usage={"input_tokens":5,"output_tokens":5}, usage_delta={"inputTokens":4,"outputTokens":6})
        if arm:
          row["selection"] = {"experiment":dict(name="bounded-fast-v1", arm=arm, percent=10, baseline=base, challenger=fast)}
        (root/f"job-{jid}.json").write_text(json.dumps(row))
        rows.append(jid)
      (root/"task-t.json").write_text(json.dumps({"id":"t","session_id":"s","jobs":rows}))
      groups = {r["arm"]:r for r in API["_delegate_analytics"](root,stamp)["fast_route_trial"]}
      self.assertEqual(set(groups), {"control","fast"})
      active = groups["fast"]
      self.assertEqual((active["items"],active["first_accepted"],active["accepted"],active["rework_items"]), (1,0,1,1))
      self.assertEqual((active["additional_attempts"],active["tell_messages"],active["message_coverage"]), (1,2,1))
      self.assertEqual((active["noncached_tokens"],active["to_accepted_worker_finish_seconds"]), (20,15))
      self.assertEqual((groups["control"]["items"],groups["control"]["first_accepted"]), (1,1))
      self.assertEqual((active["time_coverage"],active["accepted"]), (1,1))
      accepted = root/"job-j1.json"
      partial = json.loads(accepted.read_text())
      partial.pop("finished_at")
      accepted.write_text(json.dumps(partial))
      fast_group = next(r for r in API["_delegate_analytics"](root,stamp)["fast_route_trial"] if r["arm"]=="fast")
      self.assertEqual((fast_group["accepted"],fast_group["time_coverage"],fast_group["to_accepted_worker_finish_seconds"]), (1,0,0))

  def test_chain_cost_counts_retries_until_first_accepted_delivery(self):
    with tempfile.TemporaryDirectory() as td:
      root = Path(td)
      stamp = time.time()
      refs = ["infra", "fix", "deliver", "later"]
      (root/"task-index.json").write_text('["t"]')
      (root/"active.json").write_text('[]')
      (root/"session-s.json").write_text('{"host_kind":"dsh"}')
      (root/"task-t.json").write_text(json.dumps({"id":"t","session_id":"s","jobs":refs}))
      for i, (jid, effort, review) in enumerate(zip(refs, ("low","low","medium","medium"),
                                                    ("blocked","needs-work","accepted","accepted"))):
        row = {"id":jid,"task_id":"t","work_item":"item","session_id":"s","provider_name":"codex",
               "model":"sol","effort":effort,"status":"completed","review":review,"subject_verdict":None,
               "created_at":stamp-200+20*i,"finished_at":stamp-195+20*i,
               "usage_delta":{"inputTokens":60,"cachedInputTokens":50,"outputTokens":5}}
        if i==0:
          row.update(status="failed",inference_state="not_started",usage_delta=None)
        (root/f"job-{jid}.json").write_text(json.dumps(row))
      cost = API["_delegate_analytics"](root, stamp)["totals"]["accepted_item_cost"]
      self.assertEqual(cost, {"items":1,"measured_usage_items":1,"measured_time_items":1,
                              "noncached_tokens_sum":30,"elapsed_seconds_sum":45,"cross_route_items":1})

  def test_http_handler_analytics_is_authenticated_and_get_only(self) -> None:
    with tempfile.TemporaryDirectory() as d:
      root = Path(d)
      (root / 'task-index.json').write_text('[]')
      args = API['build_parser']().parse_args(['serve', '--token', 'fixture-token'])
      with patch('http.server.ThreadingHTTPServer') as server, redirect_stdout(StringIO()), redirect_stderr(StringIO()):
        API['cmd_serve'](root, {'delegate_state_dir': d}, args)
      handler_type = server.call_args.args[1]
      handler = object.__new__(handler_type)
      handler.path = '/api/delegate/analytics'
      handler.headers = {}
      handler.send_error = Mock()
      handler.send_response = Mock()
      handler.send_header = Mock()
      handler.end_headers = Mock()
      handler.wfile = BytesIO()
      handler.do_GET()
      handler.send_error.assert_called_once_with(401)
      self.assertEqual(handler.wfile.getvalue(), b'')
      handler.headers = {'X-AM-Token': 'fixture-token'}
      handler.do_GET()
      handler.send_response.assert_called_once_with(200)
      body = json.loads(handler.wfile.getvalue())
      self.assertEqual(body['coverage']['index']['task-index.json'], 'read')
      self.assertEqual(body['totals']['attempts'], 0)
      self.assertEqual(body['inference_calls'], 0)
      handler.do_POST()
      handler.send_error.assert_called_with(404)

  def test_expired_lease_activity_uses_existing_lease_observation(self) -> None:
    with tempfile.TemporaryDirectory() as d:
      root = Path(d)
      am = root / '.agents'
      for folder in ('tasks', 'leases', 'journal'):
        (am / folder).mkdir(parents=True, exist_ok=True)
      stamp = API['now']()
      for task, minutes in (('recent', 2), ('silent', 35), ('unobserved', None), ('live', 35)):
        (am / 'tasks' / f'{task}.json').write_text(json.dumps({'id': task, 'status': 'claimed', 'owner': 'codex'}))
        transcript = root / f'{task}.jsonl'
        if minutes is not None:
          transcript.touch()
          observed = stamp.timestamp() - minutes * 60
          os.utime(transcript, (observed, observed))
        (am / 'leases' / f'{task}.json').write_text(json.dumps({
          'task': task, 'agent': 'codex', 'session_path': str(transcript),
          'expires': (stamp + API['timedelta'](minutes=5 if task == 'live' else -5)).isoformat(),
        }))
      with patch.dict(os.environ, {key: d for key in ('HOME', 'CLAUDE_CONFIG_DIR', 'CODEX_HOME',
                                                      'DSH_HOME', 'ANTIGRAVITY_APP_DATA_DIR')}), \
           patch.dict(API['DASHBOARD_CACHE'], scanned=stamp.timestamp()):
        payload = API['state_payload'](am, {'delegate_state_dir': str(root / 'delegate')}, ttl=0)
      tasks = {task['id']: task for task in payload['tasks']}
      for name in ('recent', 'silent', 'unobserved'):
        self.assertEqual(tasks[name]['expired_lease_activity'], name)
        self.assertTrue(tasks[name]['lease_expired'])
        self.assertFalse(tasks[name]['lease_live'])
      self.assertIsNone(tasks['live']['expired_lease_activity'])
      self.assertTrue(tasks['live']['lease_live'])
      self.assertTrue(tasks['live']['idle'])
      self.assertEqual(payload['monitor']['task_breakdown']['expired_leases'],
                       {'recent': 1, 'silent': 1, 'unobserved': 1})


if __name__=='__main__':unittest.main()
