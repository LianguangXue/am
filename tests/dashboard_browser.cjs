// Optional UI regression: AM_PLAYWRIGHT_MODULE=/path/to/playwright node tests/dashboard_browser.cjs
const {chromium}=require(process.env.AM_PLAYWRIGHT_MODULE||'playwright');
const fs=require('node:fs');
const path=require('node:path');
const os=require('node:os');
const {execFileSync}=require('node:child_process');
const repo=path.resolve(__dirname,'..');
const artifacts=process.env.AM_UI_ARTIFACT_DIR||fs.mkdtempSync(path.join(os.tmpdir(),'am-ui-'));
fs.mkdirSync(artifacts,{recursive:true});
const assert=require('node:assert/strict');
const crypto=require('node:crypto');
const html=execFileSync(process.env.PYTHON||'python3',['-c',"import runpy; print(runpy.run_path('bin/am')['dashboard_html']({'project':'UI fixture'}))"],{cwd:repo,encoding:'utf8'});
const now=Date.now()/1000;
const sid='aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa', native='bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb';
const logical='codex-'+crypto.createHash('sha256').update(native).digest('hex').slice(0,32);
const agyNative='cccccccc-cccc-4ccc-8ccc-cccccccccccc';
const agyLogical='antigravity-'+crypto.createHash('sha256').update(agyNative).digest('hex').slice(0,32);
const sessions=[{short:'aaaaaaaa',agent:'claude-code',quiet:1,title:'回放核验主会话',progress:'保留原有会话功能',delegate_session_ids:[sid]},
 {short:'bbbbbbbb',agent:'codex',quiet:2,title:'Codex 主会话',delegate_session_ids:[native,logical]},
 {short:'cccccccc',agent:'antigravity',quiet:2,title:'反重力主会话',delegate_session_ids:[agyLogical]}];
const common={effort:'high',created_at:now-120,elapsed_seconds:120,heartbeat_age_seconds:2,progress_age_seconds:4,
 review:'pending',collected_at:null,conversation:'unknown',has_thread:true,phase:'executing',warnings:[],worker_alive:true,backend_alive:true,
 observed_tokens:24500,cached_tokens:22000,active_commands:1,parent_host:'claude-code'};
let jobs=[{...common,id:'j_live',task_id:'t',session_id:sid,label:'核对回放与冻结样本',work_item:'replay-check',agent:'codex-reviewer',provider_name:'codex',model:'gpt-6-astra',status:'running',waiting:true,
 computation_progress:{completed:2,total:7,observed_at:now}, checkpoint_at:now,checkpoint_file:'stage.manifest',checkpoint_note:'resume stage 2',native_wait_seconds:84,route_origin:"cross_backend_plan",review_round_number:2,review_of:"prior-review-id"},
 {...common,id:'j_failed',task_id:'t2',session_id:agyLogical,parent_host:'antigravity',label:'工作区准备失败',agent:'codex-builder',provider_name:'codex',model:'gpt-6.1-sol',status:'failed',waiting:false,error:'<img src=x onerror="window.pwned=1"> timeout',failure_kind:'infrastructure'},
 {...common,id:'j_complete',task_id:'t',session_id:sid,label:'整理研究结果',agent:'deepseek-docs',provider_name:'deepseek-company',model:'deepseek',status:'completed',waiting:false,review:'pending',collected_at:now,conversation:'archived'},
 {...common,id:'j_native',task_id:'t3',session_id:logical,label:'原生宿主子任务',agent:'claude-explorer',provider_name:'claude',model:'sonnet',status:'cancelled',waiting:false}];
const overview=()=>({jobs:JSON.parse(JSON.stringify(jobs)),sampled_at:Date.now()/1000,errors:0,source:'/fixture/delegate',coverage:'活动索引 + 有界历史；只读'});
const leaseTasks=['recent','silent','unobserved'].map((activity,i)=>({id:activity,title:'租约夹具 '+activity,
 status:'claimed',owner:'codex',lease_expired:true,expired_lease_activity:activity,quiet:[2,40,null][i],idle:i===1}));
const state={project:'fixture',store:'/fixture/.agents',generated:new Date().toISOString(),tasks:leaseTasks,monitor:{work_protocol:{unread_replies:[{id:'req_ui',session_id:sid}]}},sessions,hidden:[],active:['aaaaaaaa'],counts:{active:1,tasks_open:0,sessions:2},window_days:30,delegate_overview:overview()};
const group={parent_host:'antigravity',provider:'codex',model:'gpt-6-sol',effort:'high',
 attempts:3,work_items:2,unknown_work_item_attempts:0,rework:1,infrastructure_failures:0,capacity_failures:0,
 route_origin:{cross_backend_plan:2,role_auto:0,fixed_pair:1,unknown:0},
 first_pass:{accepted:1,needs_work:0,blocked:0,pending:0,unknown:1,outside_window:0,no_worker_attempt:0},
 subject_verdicts:{passed:0,'needs-work':1,blocked:0,unknown:2},
 usage:{cached_tokens:500,noncached_tokens:150,observed:2,unknown:1},
 wall_time:{seconds:120,observed:3,active:1,unknown:0},
 accepted_item_cost:{items:1,measured_usage_items:1,measured_time_items:1,noncached_tokens_sum:700,elapsed_seconds_sum:200,cross_route_items:0},
 native_wait:{seconds:15,complete:0,live:1,partial:1,unknown:1}};
const analytics={sampled_at:now,window:{start:now-7*86400,end:now},totals:group,groups:[group],
 coverage:{tasks_read:2,jobs_read:4,index:{'task-index.json':'read'},task_refs_omitted:0,
 active_refs_omitted:0,job_refs_omitted:2,record_errors:0,unplaced_jobs:0,tasks_with_history_gaps:1}};
(async()=>{
 const b=await chromium.launch({headless:true,args:['--no-sandbox']});
 try{
 const page=await b.newPage({viewport:{width:1440,height:1080},timezoneId:'Asia/Shanghai'});
 const errors=[];let posts=0,delegateReads=0,analyticsReads=0;
 page.on('pageerror',e=>errors.push(e.message));
 await page.route('http://am.fixture/**',async route=>{
  const path=new URL(route.request().url()).pathname;
  if(route.request().method()!=='GET'){posts++;return route.fulfill({status:405,body:'read-only fixture'});}
  if(path==='/')return route.fulfill({contentType:'text/html',body:html});
  if(path==='/api/state'){await new Promise(r=>setTimeout(r,3000));return route.fulfill({contentType:'application/json',body:JSON.stringify(state)});}
  if(path==='/api/delegate'){delegateReads++;return route.fulfill({contentType:'application/json',body:JSON.stringify(overview())});}
  if(path==='/api/delegate/analytics'){
   analyticsReads++;
   if(analyticsReads===2)return route.fulfill({status:503,body:'temporary fixture failure'});
   return route.fulfill({contentType:'application/json',body:JSON.stringify(analytics)});
  }
  return route.fulfill({status:404,body:''});
 });
 const start=Date.now();
 await page.goto('http://am.fixture/#delegate',{waitUntil:'domcontentloaded'});
 await page.waitForSelector('[data-job-card="j_live"]',{timeout:2000});
 const firstTaskMs=Date.now()-start;
 assert(firstTaskMs<2500,'live tasks must render before slow session snapshot');
 assert.equal(analyticsReads,0,'analytics must be on demand');
 await page.locator('[data-delegate-tab="analytics"]').click();
 await page.waitForSelector('[data-analytics-group]',{timeout:2000});
 assert.equal(analyticsReads,1);
 assert.equal(await page.locator('[data-delegate-tab="analytics"]').getAttribute('aria-pressed'),'true');
 const stats=await page.locator('[data-analytics-group]').innerText();
 for(const phrase of ['跨后端规划 2','固定模型组合 1','每个已验收工作项','gpt-6-sol','未知 1','未缓存输入 + 缓存写入 + 输出 150','部分 1']){
  assert(stats.includes(phrase),phrase);
 }
 assert((await page.locator('.job-warning').innerText()).includes('略过索引引用 2 项'));
 await page.locator('[data-refresh-analytics]').click();
 await page.waitForSelector('[role="alert"]');
 assert.equal(await page.locator('[data-analytics-group]').count(),1);
 await Promise.all([
  page.waitForResponse(r=>r.url().endsWith('/api/delegate/analytics')&&r.ok()),
  page.locator('[data-refresh-analytics]').click(),
 ]);
 await page.waitForSelector('[role="alert"]',{state:'detached'});
 assert.equal(analyticsReads,3);
 await page.locator('[data-delegate-tab="live"]').click();
 assert.equal(await page.locator('[data-job-card]').count(),4);
 await page.waitForFunction(()=>document.querySelector('[data-short="aaaaaaaa"]'));
 await page.screenshot({path:path.join(artifacts,'delegate-desktop.png')});
 await page.locator('.item[data-short=""]').click();
 assert.equal(await page.locator('h1').innerText(),'工作区概览');
 for(const text of ['会话近期仍有活动','会话长时间静默','未观测到会话活动']){
  assert(await page.locator('.alert-row').getByText(text,{exact:false}).count());
 }
 const todo=page.locator('section.mon-card').filter({hasText:'主会话待办'});
 assert.equal(await todo.locator('[data-task-jump="recent"]').count(),0);
 assert.equal(await todo.locator('[data-task-jump="silent"]').count(),1);
 assert.equal(await todo.locator('[data-copy]').count(),1);
 assert.equal(JSON.parse(await todo.locator('[data-copy]').getAttribute('data-copy')).arguments.payload.id,'req_ui');
 await todo.locator('[data-open-job="j_complete"]').click();
 assert(page.url().endsWith('#delegate/j_complete'));
 const drill=page.locator('details[data-job="j_complete"]');
 assert(await drill.evaluate(e=>e.open));
 await drill.locator('summary').click();
 jobs[2].label='变更后的任务名称';
 await page.waitForFunction(()=>document.querySelector('[data-job-card="j_complete"]')?.textContent.includes('变更后的任务名称'),null,{timeout:8000});
 assert.equal(await drill.evaluate(e=>e.open),false);
 await page.locator('.delegate-entry').click();
 assert.equal(await page.locator('h1').innerText(),'子任务工作台');
 await page.selectOption('#delegate-host','antigravity');
 assert.equal(await page.locator('[data-job-card]').count(),1);
 await page.locator('[data-job-card="j_failed"] [data-jump]').click();
 assert.equal(await page.locator('h1').innerText(),'反重力主会话');
 assert.equal(await page.locator('[data-job-card]').count(),1);
 await page.locator('.delegate-entry').click();
 await page.selectOption('#delegate-host','');
 await page.locator('[data-job-filter="active"]').click();
 assert.equal(await page.locator('[data-job-card]').count(),1);
 assert((await page.locator('[data-job-card="j_live"]').textContent()).includes('等待计算'));
 await page.selectOption('#delegate-provider','deepseek-company');
 assert.equal(await page.locator('[data-job-card]').count(),0);
 await page.selectOption('#delegate-provider','');
 await page.locator('[data-job-filter="all"]').click();
 await page.locator('#q').fill('astra');
 assert.equal(await page.locator('[data-job-card]').count(),1);
 await page.locator('#q').fill('');
 await page.locator('[data-job-card="j_live"] [data-jump]').click();
 assert.equal(await page.locator('h1').innerText(),'回放核验主会话');
 assert.equal(await page.locator('[data-job-card]').count(),2);
 await page.locator('.delegate-entry').click();
 await page.locator('[data-job-card="j_native"] [data-jump]').click();
 assert.equal(await page.locator('h1').innerText(),'Codex 主会话');
 assert.equal(await page.locator('[data-job-card]').count(),1);
 await page.locator('.delegate-entry').click();
 await page.locator('details[data-job="j_live"] summary').click();
 for(const phrase of ['最近观测进度 2 / 7','stage.manifest','resume stage 2','原生等待','跨后端规划','复审轮次','prior-review-id'])
  assert((await page.locator('[data-job-card="j_live"]').innerText()).includes(phrase),phrase);
 jobs[0]={...jobs[0],status:'completed',waiting:false,finished_at:now+5,heartbeat_age_seconds:6};
 await page.waitForFunction(()=>document.querySelector('[data-job-card="j_live"] .job-top').textContent.includes('执行完成'),null,{timeout:6000});
 assert.equal(await page.locator('details[data-job="j_live"]').evaluate(e=>e.open),true);
 assert.equal(await page.evaluate(()=>window.pwned),undefined);
 assert.equal(await page.locator('[data-job-card="j_failed"] img').count(),0);
 assert.equal(analyticsReads,3,'live polling must stay independent of analytics');
 await page.locator('#pause').click();
 await page.waitForTimeout(150);const pausedReads=delegateReads;
 await page.waitForTimeout(2800);assert.equal(delegateReads,pausedReads);
 await page.locator('#pause').click();
 await page.setViewportSize({width:390,height:844});
 await page.waitForTimeout(200);
 assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
 await page.screenshot({path:path.join(artifacts,'delegate-mobile.png'),fullPage:true});
 await page.locator('[data-delegate-tab="analytics"]').click();
 await page.waitForSelector('[data-analytics-group]');
 assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
 await page.screenshot({path:path.join(artifacts,'delegate-analytics-mobile.png'),fullPage:true});
 assert.equal(posts,0);assert.deepEqual(errors,[]);
 const report={ok:true,artifacts,firstTaskMs,delegateReads,mutations:posts,errors,checks:['slow-session-independent-first-paint','clickable-sidebar','status-filter','provider-filter','parent-host-filter','antigravity-parent-jump','search','exact-parent-jump','native-host-parent-jump','delegate-only-live-update','expanded-details-preserved','escaped-output','pause-resume','mobile-no-overflow']};
 report.analyticsReads=analyticsReads;
 report.checks.push('on-demand-analytics','analytics-refresh-recovery','expired-lease-activity','mobile-analytics-no-overflow');
 fs.writeFileSync(path.join(artifacts,'ui-acceptance.json'),JSON.stringify(report,null,2));
 console.log(JSON.stringify(report));
 }finally{await b.close();}
})().catch(e=>{console.error(e.stack);process.exit(1)});
