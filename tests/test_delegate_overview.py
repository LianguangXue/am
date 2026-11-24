"""Read-only local overview independent of am task bindings."""
import json
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch
import hashlib
import time

API=runpy.run_path(str(Path(__file__).resolve().parents[1]/'bin/am'))

class OverviewTests(unittest.TestCase):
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
        'parent_conversation_id TEXT, nesting_depth INTEGER, status TEXT, agent_name TEXT)'
      )
      conn.execute(
        'INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?, ?)',
        (main_id, 'AGY Feature', json.dumps([root.resolve().as_uri()]), '', 0, 'IDLE', ''),
      )
      conn.execute(
        'INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?, ?)',
        (sub_id, '', json.dumps([root.resolve().as_uri()]), main_id, 1, 'IDLE', 'research'),
      )
      conn.commit()
      conn.close()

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
        tail = API['load_tail'](am, limit=10)
        self.assertEqual(len(tail), 1)
        self.assertEqual(tail[0]['agent'], 'antigravity')
        self.assertEqual(tail[0]['session'], main_id)
        html = API['dashboard_html']({'project': 'agy-test'})
        self.assertIn('antigravity · 反重力', html)

if __name__=='__main__':unittest.main()
