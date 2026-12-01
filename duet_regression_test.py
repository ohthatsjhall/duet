"""Run: python3 duet_regression_test.py. Uses only disposable repos and fake agents."""
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SUPERVISOR = Path(os.environ.get('DUET_UNDER_TEST', Path(__file__).with_name('duet.ts'))).resolve()
BUN = shutil.which('bun')

FAKE_AGENT = r'''#!/usr/bin/env python3
import json, os, pathlib, subprocess, sys
p = pathlib.Path
prompt = sys.stdin.read()
scenario = os.environ.get('DUET_TEST_SCENARIO', '')
review = 'You are the INDEPENDENT REVIEWER.' in prompt
simplify = 'You are the CONDENSER' in prompt
trim = 'You are the TRIMMER' in prompt
def commit(msg):
    subprocess.run(['git','add','-A'],check=True,stdout=subprocess.DEVNULL)
    subprocess.run(['git','commit','-qm',msg],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
final = p.cwd().name == 'integration'
log = p(os.environ['DUET_TEST_CALLS'])
def reply(result):
    if p(sys.argv[0]).name == 'codex':
        p(sys.argv[sys.argv.index('-o')+1]).write_text(json.dumps(result)); print(json.dumps({'type':'turn.completed'}))
    else:
        print(json.dumps({'subtype':'success','is_error':False,'structured_output':result}))
if 'SANDBOX PROBE' in prompt:
    import re
    if scenario != 'sandbox-blocked':
        subprocess.run(['sh', re.search(r'sh (\S+probe\.sh)', prompt).group(1)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    reply({'status':'completed','summary':'probe','commits':[],'checks_run':[],'decision_requests':[],'deviations':[]})
    sys.exit(0)
if 'You are the FLAGS REVIEWER' in prompt:
    with log.open('a') as f:
        f.write(json.dumps({'review':False,'final':True,'simplify':False,'flags':True,'prompt':prompt,'args':sys.argv,'secret':False,'bg_disabled':False,'api_keys':[]})+'\n')
    reply({'summary':'Fixture flags summary','calls':[{'title':'Check the auto-accepted copy choice','why':'fixture','where':'D-01'}],'contradictions':[],'live_only':['Run the smoke against testnet']})
    sys.exit(0)
if scenario == 'usage-limit' and not review and p(sys.argv[0]).name == 'codex':
    hits = log.with_name('limit-hits'); n = int(hits.read_text()) if hits.exists() else 0
    if n < 3:
        hits.write_text(str(n + 1)); print(json.dumps({'type':'turn.failed','error':{'message':"You've hit your usage limit. Try again later."}})); sys.exit(1)
if scenario == 'slow-build' and not review and p.cwd().name != 'integration':
    import time; time.sleep(30)
if scenario == 'review-crash-once' and review and p(sys.argv[0]).name == 'codex':
    flag = log.with_name('review-crashed')
    if not flag.exists():
        flag.write_text('1'); print(json.dumps({'type':'thread.started','thread_id':'simulated'})); sys.stdout.flush(); os._exit(139)
with log.open('a') as f:
    f.write(json.dumps({'review':review, 'final':final, 'simplify':simplify, 'trim':trim, 'prompt':prompt, 'args':sys.argv, 'secret':p('secret.env').exists(), 'bg_disabled':os.environ.get('CLAUDE_CODE_DISABLE_BACKGROUND_TASKS')=='1', 'api_keys':[k for k in ('ANTHROPIC_API_KEY','ANTHROPIC_AUTH_TOKEN','OPENAI_API_KEY','CODEX_API_KEY') if k in os.environ]})+'\n')
if review:
    result = {'verdict':'APPROVED','summary':'Acceptance inspected','findings':[], 'coverage':['fixture acceptance'], 'limitations':[]}
    if scenario == 'empty-revise': result['verdict'] = 'REVISE'
    if ((scenario == 'revise-once' or scenario.startswith('trim-')) and not final) or (scenario == 'final-revise-once' and final):
        prior=[json.loads(line) for line in log.read_text().splitlines()]
        if len([r for r in prior if r['review'] and r['final']==final])==1:
            result['verdict']='REVISE'
            result['findings']=[{'id':'F1','severity':'high','axis':'spec','path':'behavior.txt','evidence':'Fixture correction required','fix':'Correct fixture'}]
    if scenario == 'critical':
        if '--json-schema' in sys.argv:
            schema=json.loads(sys.argv[sys.argv.index('--json-schema')+1])
        else:
            schema=json.loads(p(sys.argv[sys.argv.index('--output-schema')+1]).read_text())
        if 'critical' not in schema['properties']['findings']['items']['properties']['severity']['enum']:
            sys.exit(2)
        result['findings']=[{'id':'F1','severity':'critical','axis':'spec','path':'behavior.txt','evidence':'Fixture privacy leak','fix':'Remove leak'}]
    if scenario == 'medium':
        result['verdict'] = 'REVISE'
        result['findings'] = [{'id':'F1','severity':'medium','axis':'standards','path':'behavior.txt','evidence':'Comment could be clearer','fix':'Clarify comment'}]
    if scenario == 'final-flat' and final:
        result['verdict'] = 'REVISE'
        result['findings'] = [{'id':'R1','severity':'high','axis':'spec','path':'behavior.txt','evidence':'A new race every round','fix':'Add more code'}]
elif trim or simplify:
    if (trim and scenario == 'trim-shrinks') or (simplify and scenario == 'condense-shrinks'):
        p('padding.txt').write_text('one\n'); commit('Trim padding')
    if trim and scenario == 'trim-grows':
        p('padding.txt').write_text('1\n2\n3\n4\n5\n6\n'); commit('Grow padding')
    if trim and scenario == 'trim-red':
        p('padding.txt').unlink(); commit('Remove padding')
    result = {'status':'completed','summary':'# Lean target\nKeep behavior.txt; padding can go.','commits':[], 'checks_run':[], 'decision_requests':[], 'deviations':[]}
else:
    if not final:
        p('behavior.txt').write_text('implemented\n')
        if scenario.startswith(('trim-','condense-')): p('padding.txt').write_text('a\nb\nc\n')
        if scenario == 'migrations':
            p('migrations').mkdir(exist_ok=True)
            p('migrations/0001_a.sql').write_text('create a;\n'); p('migrations/0002_b.sql').write_text('create b;\n')
        if scenario == 'semantic-conflict': p(f'part-{p.cwd().name}.txt').write_text('ticket part\n')
        subprocess.run(['git','add','-A'],check=True,stdout=subprocess.DEVNULL)
        subprocess.run(['git','commit','--allow-empty','-qm','Implement fixture'],check=True,stdout=subprocess.DEVNULL)
    if scenario == 'leaves-server' and not final:
        server=subprocess.Popen(['sleep','300'],cwd=os.getcwd(),start_new_session=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        p(os.environ['DUET_TEST_CALLS']).with_name('server.pid').write_text(str(server.pid))
    if scenario == 'semantic-conflict' and not final and 'FIX ONLY THESE' in prompt:
        if 'INTEGRATE' in prompt.split('FIX ONLY THESE')[1].split('DO NOT FIX')[0]:
            p('resolved.txt').write_text('reconciled with integration\n')
            subprocess.run(['git','add','resolved.txt'],check=True,stdout=subprocess.DEVNULL)
            subprocess.run(['git','commit','-qm','Resolve semantic conflict'],check=True,stdout=subprocess.DEVNULL)
    if scenario == 'commit-fails' and not final:
        p('behavior.txt').write_text('uncommitted correction\n')
        common=subprocess.check_output(['git','rev-parse','--git-common-dir'],text=True).strip()
        hook=p(common)/'hooks'/'pre-commit'
        hook.write_text('#!/bin/sh\nexit 1\n'); hook.chmod(0o755)
    result = {'status':'completed','summary':'Fixture built','commits':[], 'checks_run':[], 'decision_requests':[], 'deviations':[]}
    if (scenario == 'environment-blocked' or (scenario == 'environment-blocked-02' and p.cwd().name == '02')) and not final:
        result['status']='blocked'
        result['summary']='Sandbox refused to commit or bind ports'
        result['deviations']=['git could not create index.lock']
    if scenario in ('autopilot-decision','autopilot-hard') and not final and p.cwd().name == '01' and 'DECISIONS ANSWERED BY THE OWNER' not in prompt:
        result['status']='blocked'
        result['summary']='Two reversible product choices'
        result['decision_requests']=[{'id':'D','title':'Choose the empty-state copy','question':'Which empty-state copy ships?','options':['A','B'],'recommendation':'A','blocks_ticket':True,'boundary':'money' if scenario=='autopilot-hard' else 'product'}]
    if scenario == 'owner-decision' and not final:
        result['status']='blocked'
        result['summary']='No safe reversible choice exists'
        result['decision_requests']=[{'id':'D','title':'Choose retention policy','question':'Which irreversible retention policy applies?','options':['A','B'],'recommendation':'A','blocks_ticket':True}]
if simplify and scenario.startswith('simplify-'):
    p('simplify-note.txt').write_text('preserved partial work\n')
    if scenario == 'simplify-cli-fails': sys.exit(1)
    result['status'] = 'blocked' if scenario == 'simplify-blocked' else 'failed'
    result['summary'] = 'Fixture simplify did not complete'
if review and final and scenario == 'reviewer-commits':
    p('behavior.txt').write_text('unreviewed change\n')
    subprocess.run(['git','add','behavior.txt'],check=True)
    subprocess.run(['git','commit','-qm','Unexpected reviewer edit'],check=True)
if final and not review and not simplify and scenario == 'fix-failed':
    result['status']='failed'; result['summary']='Fixture final repair failed'
if p(sys.argv[0]).name == 'codex':
    p(sys.argv[sys.argv.index('-o')+1]).write_text(json.dumps(result))
    print(json.dumps({'type':'thread.started','thread_id':'simulated'}))
    if scenario == 'codex-crash-before-turn':
        sys.stdout.flush(); os._exit(139)
    if scenario == 'codex-crash-after-reply':
        print(json.dumps({'type':'turn.completed','usage':{}})); sys.stdout.flush(); os._exit(139)
else:
    print(json.dumps({'subtype':'success','is_error':False,'structured_output':result}))
'''

FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ['DUET_TEST_GH_CALLS'], 'a') as f: f.write(json.dumps(args) + '\n')
if args[:2] == ['repo', 'view']: print('acme/widgets'); sys.exit(0)
if args[0] == 'api':
    path = [a for a in args[1:] if not a.startswith('--')][0].split('?')[0]
    data = json.loads(open(os.environ['DUET_TEST_GH']).read()).get(path, [])
    print(json.dumps([data] if '--slurp' in args else data)); sys.exit(0)
if args[:2] == ['pr', 'create']: print('https://github.com/acme/widgets/pull/9')
if args[:2] == ['issue', 'create']: print('https://github.com/acme/widgets/issues/77')
'''

FAKE_NPX = r'''#!/usr/bin/env python3
import json, os, pathlib, sys
calls = pathlib.Path(os.environ['DUET_TEST_CALLS']).with_name('npx-calls.jsonl')
with calls.open('a') as f: f.write(json.dumps({'args':sys.argv[1:],'cache':os.environ.get('FALLOW_CACHE_DIR','')})+'\n')
codes = os.environ.get('DUET_TEST_FALLOW_EXITS','0').split(',')
n = len(calls.read_text().splitlines())
print('fallow: fixture finding'); sys.exit(int(codes[min(n, len(codes)) - 1]))
'''

class FakeJev:
    """TypeSafe's Jev endpoint: every owner question gets `owner`, every severity question `blocks`."""
    def __init__(self, owner=0.0, blocks=0.0, status=200):
        jev = self; self.requests = []
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args): pass
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                jev.requests.append(body)
                if status != 200:
                    self.send_response(status); self.end_headers(); self.wfile.write(b'unavailable'); return
                answers = {k: {'type':'noul','noul': owner if k == 'owner' else blocks} for k in body['questions']}
                data = json.dumps({'answers':answers,'model':body['model']}).encode()
                self.send_response(200); self.send_header('Content-Type','application/json'); self.end_headers(); self.wfile.write(data)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f'http://127.0.0.1:{self.server.server_address[1]}/v1/systemone'


def gh_issue(number, title, body='', state='open'):
    return {'number':number, 'title':title, 'body':body, 'state':state}

class DuetCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='duet-cli-regression-', dir='/tmp')
        self.root = Path(self.tmp.name)
        self.repo = self.root/'repo'; self.repo.mkdir()
        self.home = self.root/'duet-home'; self.home.mkdir()
        self.bin = self.root/'bin'; self.bin.mkdir()
        for agent in ('codex','claude'):
            executable = self.bin/agent
            executable.write_text(FAKE_AGENT); executable.chmod(0o755)
        self.calls = self.root/'calls.jsonl'
        self.env = {**os.environ, 'DUET_HOME':str(self.home),
                    'PATH':str(self.bin)+os.pathsep+os.environ['PATH'],
                    'DUET_TEST_CALLS':str(self.calls), 'DUET_TEST_SCENARIO':'',
                    'GIT_CONFIG_GLOBAL':os.devnull, 'GIT_CONFIG_NOSYSTEM':'1',
                    'GIT_TERMINAL_PROMPT':'0', 'DUET_RETRY_DELAY_SECONDS':'0'}
        for key in ('GIT_DIR','GIT_WORK_TREE','GIT_INDEX_FILE','GIT_COMMON_DIR','TYPESAFE_API_KEY'):
            self.env.pop(key,None)
        self.git('init','-q'); self.git('config','user.email','fixture@example.test')
        self.git('config','user.name','Duet fixture'); self.git('config','commit.gpgsign','false')
        (self.repo/'initial.txt').write_text('preserve original checkout\n')
        self.git('add','.'); self.git('commit','-qm','Initial fixture')
        self.base = self.git('rev-parse','HEAD').stdout.strip()
        self.feature = self.root/'feature'; (self.feature/'issues').mkdir(parents=True)
        self.spec = self.feature/'PRD.md'; self.spec.write_text('# Fixture\nImplement behavior.txt.\n')
        self.ticket = self.feature/'issues/01-behavior.md'
        self.ticket.write_text('# 01: Implement behavior\n\n**Blocked by:** None\n\n**Status:** ready-for-agent\n\n- [ ] behavior.txt contains implemented.\n')

    def tearDown(self):
        self.tmp.cleanup()

    def git(self,*args):
        return subprocess.run(['git',*args],cwd=self.repo,env=self.env,text=True,capture_output=True,check=True)

    def cli(self,*args,timeout=12):
        proc = subprocess.Popen([BUN,str(SUPERVISOR),*args],cwd=self.repo,env=self.env,text=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE,start_new_session=True)
        try:
            stdout,stderr=proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid,signal.SIGKILL)
            proc.communicate()
            raise
        result = subprocess.CompletedProcess(proc.args,proc.returncode,stdout,stderr)
        self.last_output = result.stdout+'\n'+result.stderr
        return result

    def start(self,scenario='',builder='codex',flags=(),timeout=12,**config):
        self.env['DUET_TEST_SCENARIO']=scenario
        (self.repo/'.duet.json').write_text(json.dumps({'check':'true','parallel':1,**config}))
        result=self.cli('start','--spec',str(self.spec),'--builder',builder,*flags,timeout=timeout)
        runs=list((self.home/'runs').glob('*/state.json'))
        self.assertEqual(len(runs),1,self.last_output)
        self.run_path=runs[0].parent
        self.state=json.loads(runs[0].read_text())
        return result

    def records(self):
        return [json.loads(line) for line in self.calls.read_text().splitlines()]

    def test_agents_never_inherit_api_keys_from_shell_or_dotenv(self):
        self.env['ANTHROPIC_API_KEY']='sk-ant-shell'; self.env['OPENAI_API_KEY']='sk-shell'
        (self.repo/'.env.local').write_text('ANTHROPIC_AUTH_TOKEN=dotenv\nCODEX_API_KEY=dotenv\n')
        with open(self.repo/'.git/info/exclude','a') as f: f.write('.env.local\n')
        for builder in ('claude','codex'):
            self.start(builder=builder)
            self.assertTrue(self.records(),self.last_output)
            self.assertEqual([r['api_keys'] for r in self.records() if r['api_keys']],[],self.last_output)
            shutil.rmtree(self.home/'runs'); self.calls.unlink()

    def test_blocking_ticket_review_policy_preserves_strict_gate(self):
        self.start('empty-revise',ticketReviewPolicy='blocking')
        self.assertEqual(self.state['phase'],'stopped',self.last_output)
        self.assertEqual(self.state['tickets']['01']['status'],'needs_decision')
        self.assertNotIn('done (duet:',self.ticket.read_text())
        self.assertEqual(self.git('rev-parse',self.state['branch']).stdout.strip(),self.base)

    def test_final_check_failure_stops_after_two_fixes(self):
        self.start(checkFinal='false')
        self.assertEqual(self.state['phase'],'stopped',self.last_output)
        repairs=[r for r in self.records() if r['final'] and not r['review'] and not r['simplify']]
        self.assertEqual(len(repairs),2)
        self.assertEqual(len(list((self.run_path/'jobs/final').glob('check-*.log'))),3)
        self.assertEqual(len(list((self.run_path/'jobs/final').glob('fix-*'))),2)

    def test_check_failure_does_not_skip_first_independent_review(self):
        marker=self.root/'check-failed-once'
        check=f'if [ -f behavior.txt ] && [ ! -f "{marker}" ]; then touch "{marker}"; exit 1; fi'
        self.start(check=check)
        self.assertEqual(self.state['phase'],'done',self.last_output)
        first_review=next(r for r in self.records() if r['review'])
        self.assertNotIn('THIS IS A RE-REVIEW',first_review['prompt'])

    def test_repeat_review_reviews_the_fix_not_the_branch(self):
        self.start('revise-once')
        self.assertEqual(self.state['phase'],'done',self.last_output)
        reviews=[r for r in self.records() if r['review'] and not r['final']]
        self.assertEqual(len(reviews),2)
        self.assertIn('PRIOR FINDINGS',reviews[1]['prompt'])
        self.assertIn('THIS IS A RE-REVIEW of the fix, not of the branch',reviews[1]['prompt'])
        self.assertIn('Do not raise new findings on code unchanged since the prior review unless critical',reviews[1]['prompt'])
        for r in reviews:
            self.assertIn('axis: "lean"',r['prompt']); self.assertIn('Rare timing races',r['prompt'])
        fix=next(r['prompt'] for r in self.records() if 'FIX ONLY THESE' in r['prompt'])
        self.assertIn('accepted risk per spec',fix); self.assertIn('fixed by deleting',fix)

    def test_critical_findings_are_carried_but_still_block_the_final_gate(self):
        self.start('critical')
        self.assertEqual(self.state['tickets']['01']['status'],'merged',self.last_output)
        self.assertEqual(self.state['tickets']['01']['carriedReview']['findings'][0]['severity'],'critical')
        self.assertEqual(self.state['phase'],'stopped',self.last_output)
        self.assertEqual(self.state['finalStep'],'review')
        self.assertIn('critical',self.ticket.read_text())
        self.assertNotEqual(self.git('rev-parse',self.state['branch']).stdout.strip(),self.base)

    def test_ticket_review_limit_carries_findings_into_final_reconciliation(self):
        self.start('revise-once',maxRounds=1)
        self.assertEqual(self.state['phase'],'done',self.last_output)
        ticket=self.state['tickets']['01']
        self.assertEqual(ticket['status'],'merged')
        self.assertEqual(ticket['carriedReview']['findings'][0]['id'],'F1')
        self.assertEqual(self.state['decisions'],{})
        ticket_reviews=[r for r in self.records() if r['review'] and not r['final']]
        self.assertEqual(len(ticket_reviews),1)
        reconcile=next(r for r in self.records() if r['final'] and not r['review'] and not r['simplify'])
        self.assertIn('unresolved per-ticket review findings',reconcile['prompt'])
        self.assertIn('F1',reconcile['prompt'])
        final_review=next(r for r in self.records() if r['review'] and r['final'])
        self.assertIn('PER-TICKET REVIEW ITEMS CARRIED',final_review['prompt'])
        self.assertIn('F1',final_review['prompt'])

    def test_true_owner_decision_still_stops_the_ticket(self):
        self.start('owner-decision')
        self.assertEqual(self.state['phase'],'stopped',self.last_output)
        self.assertEqual(self.state['tickets']['01']['status'],'needs_decision')
        self.assertEqual(len(self.state['decisions']),1)
        self.assertEqual(self.git('rev-parse',self.state['branch']).stdout.strip(),self.base)

    def test_builder_is_told_to_choose_safe_reversible_defaults(self):
        self.start()
        builder=next(r for r in self.records() if not r['review'] and not r['final'])
        self.assertIn('simplest reversible choice',builder['prompt'])
        self.assertIn('Missing tests, documentation, contract assertions, refactors',builder['prompt'])

    def test_rejected_commit_preserves_work_and_never_requests_review(self):
        self.start('commit-fails')
        self.assertEqual(self.state['tickets']['01']['status'],'failed',self.last_output)
        self.assertFalse(any(r['review'] for r in self.records()))
        wt=Path(self.state['tickets']['01']['worktree'])
        self.assertEqual((wt/'behavior.txt').read_text(),'uncommitted correction\n')
        self.assertEqual(self.git('rev-parse',self.state['branch']).stdout.strip(),self.base)

    def test_check_cannot_approve_a_dirty_tree(self):
        self.start(check='if [ -f behavior.txt ]; then echo changed-by-check > behavior.txt; fi')
        self.assertEqual(self.state['tickets']['01']['status'],'failed',self.last_output)
        self.assertFalse(any(r['review'] for r in self.records()))
        self.assertEqual(self.git('rev-parse',self.state['branch']).stdout.strip(),self.base)
        logs=list((self.run_path/'jobs/01').glob('check-*.log'))
        self.assertTrue(any('worktree' in p.read_text().lower() for p in logs))

    def test_repository_instructions_reach_every_agent_phase(self):
        self.start(extraInstructions='Keep the fixture developer servers untouched.')
        self.assertEqual(self.state['phase'],'done',self.last_output)
        for record in self.records():
            self.assertIn('Keep the fixture developer servers untouched.',record['prompt'])

    def test_red_integration_check_sends_the_conflict_back_as_blocking(self):
        # Two parallel tickets that merge cleanly but break the integrated check together.
        (self.feature/'issues/02-sibling.md').write_text('# 02: Sibling\n\n**Blocked by:** None\n\n**Status:** ready-for-agent\n')
        red_when_combined = '[ "$(ls part-*.txt 2>/dev/null | wc -l)" -lt 2 ] || [ -f resolved.txt ]'
        self.start('semantic-conflict',parallel=2,check=red_when_combined)
        self.assertEqual(self.state['phase'],'done',self.last_output)
        fixes=[r['prompt'] for r in self.records() if not r['review'] and 'FIX ONLY THESE' in r['prompt']]
        self.assertTrue(any('INTEGRATE' in f.split('FIX ONLY THESE')[1].split('DO NOT FIX')[0] for f in fixes))
        self.assertTrue(any('post-merge-check.log' in f for f in fixes))

    def test_builders_climb_the_ladder_and_reviewers_do_not(self):
        self.start('revise-once')
        self.assertEqual(self.state['phase'],'done',self.last_output)
        builds=[r['prompt'] for r in self.records() if not r['review']]
        reviews=[r['prompt'] for r in self.records() if r['review']]
        self.assertTrue(builds and reviews)
        for prompt in builds: self.assertIn('ECONOMY',prompt)
        for prompt in reviews: self.assertNotIn('ECONOMY',prompt)
        self.assertTrue(any('prefer reusing or deleting' in p for p in builds if 'FIX ONLY THESE' in p))
        self.assertTrue(any('ponytail-review' in r['prompt'] for r in self.records() if r['simplify']))

    def test_worktree_files_reach_every_worktree_but_are_never_committed(self):
        (self.repo/'.gitignore').write_text('secret.env\n'); self.git('add','.gitignore'); self.git('commit','-qm','Ignore secret')
        (self.repo/'secret.env').write_text('KEY=local\n')
        self.start(worktreeFiles=['secret.env','missing.env'])
        self.assertEqual(self.state['phase'],'done',self.last_output)
        builds=[r for r in self.records() if not r['review']]
        self.assertTrue(builds and all(r['secret'] for r in builds))
        self.assertNotIn('secret.env',self.git('ls-tree','-r','--name-only',self.state['branch']).stdout)

    def test_ui_work_is_verified_in_a_browser_and_reviewed_from_its_evidence(self):
        self.start()
        self.assertEqual(self.state['phase'],'done',self.last_output)
        tickets=[r['prompt'] for r in self.records() if not r['review'] and not r['final']]
        reviews=[r['prompt'] for r in self.records() if r['review']]
        for prompt in tickets:
            self.assertIn('agent-browser',prompt); self.assertIn('impeccable',prompt)
        for prompt in reviews: self.assertIn('browser evidence',prompt)

    def test_claude_builds_start_with_the_implement_slash_command(self):
        self.start(builder='claude')
        self.assertEqual(self.state['phase'],'done',self.last_output)
        first=[r['prompt'] for r in self.records() if not r['review'] and not r['final']][0]
        self.assertTrue(first.startswith('/implement '),first[:80])

    def test_codex_builds_do_not_use_slash_commands(self):
        self.start(builder='codex')
        first=[r['prompt'] for r in self.records() if not r['review'] and not r['final']][0]
        self.assertFalse(first.startswith('/'),first[:80])

    def test_headless_claude_runs_subagents_in_the_foreground(self):
        # In `claude -p` with a required JSON result, ending a turn to wait for background agents ends
        # the job: the session demands the result and the builder reports its unfinished work as failed.
        self.start(builder='claude')
        claude=[r for r in self.records() if r['args'][0].endswith('claude')]
        self.assertTrue(claude and all(r['bg_disabled'] for r in claude))

    def test_a_codex_crash_after_a_completed_turn_keeps_its_reply(self):
        self.start('codex-crash-after-reply',builder='claude')
        self.assertEqual(self.state['phase'],'done',self.last_output)
        self.assertEqual(self.state['tickets']['01']['lastReview']['verdict'],'APPROVED')

    def test_a_codex_crash_before_its_turn_completes_still_fails(self):
        self.start('codex-crash-before-turn',builder='claude')
        self.assertEqual(self.state['tickets']['01']['status'],'failed',self.last_output)
        self.assertIn('139',self.state['tickets']['01']['note'])

    def test_processes_a_builder_leaves_in_its_worktree_are_stopped(self):
        # A dev server left running in the worktree competes with the check for the same files and memory.
        self.start('leaves-server')
        self.assertEqual(self.state['phase'],'done',self.last_output)
        pid=int((self.root/'server.pid').read_text())
        try:
            os.kill(pid,0); alive=True
        except ProcessLookupError:
            alive=False
        if alive: os.kill(pid,9)
        self.assertFalse(alive)

    def test_final_repeat_review_receives_previous_review_commit(self):
        self.start('final-revise-once')
        self.assertEqual(self.state['phase'],'done',self.last_output)
        reviews=[r for r in self.records() if r['review'] and r['final']]
        self.assertEqual(len(reviews),2)
        self.assertIn('THIS IS A RE-REVIEW',reviews[1]['prompt'])
        previous_head=reviews[0]['prompt'].split('Head commit: ')[1].splitlines()[0]
        self.assertIn('git diff '+previous_head+'..',reviews[1]['prompt'])

    def test_final_reviewer_cannot_approve_a_different_commit(self):
        self.start('reviewer-commits')
        self.assertEqual(self.state['phase'],'stopped',self.last_output)
        self.assertIn('reviewer',self.state['stopReason'])

    def test_failed_final_fix_stops_without_claiming_completion(self):
        self.start('fix-failed',checkFinal='false')
        self.assertEqual(self.state['phase'],'stopped',self.last_output)
        self.assertIn('fix did not complete',self.state['stopReason'])
        self.assertEqual(len([r for r in self.records() if r['final'] and not r['review'] and not r['simplify']]),1)

    def test_check_cannot_approve_when_it_changes_head(self):
        self.start(check='if [ -f behavior.txt ]; then git commit --allow-empty -qm unexpected-check-commit; fi')
        self.assertEqual(self.state['tickets']['01']['status'],'failed',self.last_output)
        self.assertFalse(any(r['review'] for r in self.records()))

    def test_medium_notes_do_not_block_success(self):
        self.start('medium')
        self.assertEqual(self.state['phase'],'done',self.last_output)
        self.assertIn('medium',self.ticket.read_text())

    def test_both_builder_adapters_complete_without_touching_original_checkout(self):
        self.start(builder='claude')
        self.assertEqual(self.state['phase'],'done',self.last_output)
        self.assertEqual(self.git('rev-parse','HEAD').stdout.strip(),self.base)
        self.assertFalse((self.repo/'behavior.txt').exists())
        self.assertEqual(self.git('show',self.state['branch']+':behavior.txt').stdout,'implemented\n')
        self.assertIn('done (duet:',self.ticket.read_text())

    def test_plan_prints_explicit_model_selection(self):
        result=self.cli('plan','--spec',str(self.spec),'--builder','claude','--reviewer','codex',
                        '--claude-model','claude-opus-5[1m]','--codex-model','gpt-5.6-sol',
                        '--check','true')
        self.assertEqual(result.returncode,0,self.last_output)
        self.assertIn('models    claude=claude-opus-5[1m]',result.stdout)
        self.assertIn('codex=gpt-5.6-sol',result.stdout)
        self.assertIn('reviews   tickets=carry-to-final    final=blocking',result.stdout)

    def github_spec(self, subs, blockers):
        gh=self.bin/'gh'; gh.write_text(FAKE_GH); gh.chmod(0o755)
        self.gh_calls=self.root/'gh-calls.jsonl'; self.env['DUET_TEST_GH_CALLS']=str(self.gh_calls)
        fixtures={'repos/acme/widgets/issues/2':gh_issue(2,'Widget API','The spec body.'),
                  'repos/acme/widgets/issues/2/sub_issues':subs}
        for n,bs in blockers.items(): fixtures[f'repos/acme/widgets/issues/{n}/dependencies/blocked_by']=bs
        (self.root/'gh.json').write_text(json.dumps(fixtures)); self.env['DUET_TEST_GH']=str(self.root/'gh.json')

    def gh_records(self):
        return [json.loads(line) for line in self.gh_calls.read_text().splitlines()]

    def test_usage_limits_wait_instead_of_failing_the_ticket(self):
        self.env['DUET_LIMIT_DELAY_SECONDS']='0'
        self.start('usage-limit')
        self.assertEqual(self.state['phase'],'done',self.last_output)
        self.assertEqual((self.root/'limit-hits').read_text(),'3')
        events=(self.run_path/'events.jsonl').read_text()
        self.assertEqual(events.count('hit a usage limit'),3,events)
        self.assertNotIn('retry 1/2',events)

    def test_claude_reviewers_may_run_read_only_git_in_every_common_form(self):
        self.start(builder='codex')
        review=[r for r in self.records() if r['review']][0]['args']
        for rule in ('Bash(git diff:*)','Bash(git -C * diff *)','Bash(git --no-pager log *)','Bash(git -C * --no-pager show *)'):
            self.assertIn(rule, review)
        self.assertFalse([a for a in review if a.startswith('Bash(git -C') and not any(f' {s} ' in a for s in ('diff','log','show','status','ls-files','blame'))], review)
        self.assertNotIn('Bash(git commit:*)', review)
        for rule in ('Bash(ls:*)','Bash(wc:*)','Bash(head:*)','Bash(tail:*)'): self.assertIn(rule, review)
        self.assertFalse([a for a in review if a.startswith('Bash(sed')], review)
        self.assertNotIn('Bash(find:*)', review)
        prompt=[r for r in self.records() if r['review']][0]['prompt']
        self.assertIn('A refused call refuses that command only', prompt)

    def test_plan_reads_a_github_spec_and_its_blocked_by_graph(self):
        spike=gh_issue(6,'Spike'); spike['labels']=[{'name':'ready-for-human'}]
        self.github_spec([gh_issue(3,'Tooling'),gh_issue(4,'Markets'),gh_issue(5,'Done already',state='closed'),spike],
                         {4:[gh_issue(3,'Tooling'),gh_issue(1,'Old closed blocker',state='closed')]})
        result=self.cli('plan','--spec','#2','--check','true')
        self.assertEqual(result.returncode,0,self.last_output)
        self.assertIn('acme/widgets#2 (GitHub sub-issues)',result.stdout)
        self.assertIn('04 Markets  ← blocked by 03',result.stdout)
        self.assertIn('05 (done) Done already',result.stdout)
        self.assertIn('frontier  03\n',result.stdout)
        self.assertIn('#6 Spike  (ready-for-human: not built)',result.stdout)
        self.assertNotIn('06 Spike',result.stdout)
        self.assertFalse(list((self.home/'runs').glob('*')), 'plan must not create a run')

    def test_plan_refuses_a_ticket_blocked_by_an_open_issue_outside_the_spec(self):
        self.github_spec([gh_issue(3,'Tooling')],{3:[gh_issue(40,'Elsewhere')]})
        result=self.cli('plan','--spec','acme/widgets#2','--check','true')
        self.assertNotEqual(result.returncode,0)
        self.assertIn('#3 is blocked by open issues outside acme/widgets#2: #40',self.last_output)

    def test_pull_writes_a_github_spec_that_plans_like_a_local_one(self):
        self.github_spec([gh_issue(3,'Tooling'),gh_issue(4,'Markets')],{4:[gh_issue(3,'Tooling')]})
        out=self.root/'pulled'
        result=self.cli('pull','--spec','#2','--out',str(out))
        self.assertEqual(result.returncode,0,self.last_output)
        spec=out/'widget-api'/'spec.md'
        self.assertTrue(spec.exists(),self.last_output)
        calls_before=len(self.gh_records())
        plan=self.cli('plan','--spec',str(spec),'--check','true')
        self.assertEqual(plan.returncode,0,self.last_output)
        self.assertIn('04 Markets  ← blocked by 03',plan.stdout)
        self.assertEqual(len(self.gh_records()),calls_before,'a pulled spec must not touch GitHub')

    def test_a_github_spec_is_pinned_labelled_commented_and_closed_by_the_pr(self):
        self.github_spec([gh_issue(3,'Implement behavior','- [ ] behavior.txt contains implemented.')],{})
        origin=self.root/'origin.git'
        subprocess.run(['git','init','-q','--bare',str(origin)],check=True,env=self.env)
        self.git('remote','add','origin',str(origin))
        (self.repo/'.duet.json').write_text(json.dumps({'check':'true','parallel':1,'push':True,'pr':True}))
        self.cli('start','--spec','#2','--builder','codex')
        state=json.loads(next((self.home/'runs').glob('*/state.json')).read_text())
        self.assertEqual(state['phase'],'done',self.last_output)
        self.assertEqual(state['remote']['repo'],'acme/widgets')
        pinned=Path(state['tickets']['03']['source'])
        self.assertTrue(str(pinned).startswith(str(self.home/'runs')),pinned)
        self.assertIn('done (duet:',pinned.read_text())
        calls=self.gh_records()
        edits=[c for c in calls if c[:2]==['issue','edit']]
        self.assertEqual(edits[0],['issue','edit','3','--repo','acme/widgets','--add-label','duet:in-progress'])
        self.assertEqual(edits[-1],['issue','edit','3','--repo','acme/widgets','--remove-label','duet:in-progress','--add-label','duet:merged'])
        comments=[c for c in calls if c[:2]==['issue','comment']]
        self.assertEqual(len(comments),1,comments)
        self.assertIn('merged into',comments[0][-1])
        pr=[c for c in calls if c[:2]==['pr','create']]
        self.assertEqual(len(pr),1,self.last_output)
        self.assertIn('Closes acme/widgets#3',pr[0][pr[0].index('--body')+1])

    def test_teardown_removes_derived_state_but_preserves_branch_and_audit(self):
        self.start()
        self.assertEqual(self.state['phase'],'done',self.last_output)
        run_id=self.state['id']; integration=Path(self.state['integrationWorktree'])
        integration_branch=self.state['branch']; ticket_branch=self.state['tickets']['01']['branch']
        jobs=self.run_path/'jobs'
        self.assertTrue(integration.exists())
        self.assertEqual(self.git('rev-parse','--verify',integration_branch).returncode,0)
        self.assertEqual(self.git('rev-parse','--verify',ticket_branch).returncode,0)

        result=self.cli('teardown',run_id)
        self.assertEqual(result.returncode,0,self.last_output)
        self.assertFalse(integration.exists())
        self.assertEqual(self.git('rev-parse','--verify',integration_branch).returncode,0)
        missing=subprocess.run(['git','rev-parse','--verify',ticket_branch],cwd=self.repo,
                               env=self.env,text=True,capture_output=True)
        self.assertNotEqual(missing.returncode,0)
        self.assertTrue(jobs.exists())
        state=json.loads((self.run_path/'state.json').read_text())
        self.assertEqual(state['teardown']['retainedBranch'],integration_branch)
        self.assertIn(str(integration),state['teardown']['removedWorktrees'])

        status=self.cli('status',run_id)
        self.assertIn('done. worktrees cleaned',status.stdout)
        self.assertNotIn('integration worktree:',status.stdout)
        repeated=self.cli('teardown',run_id)
        self.assertEqual(repeated.returncode,0,self.last_output)
        self.assertIn('already torn down',repeated.stdout)

    def test_teardown_refuses_a_run_that_is_not_done(self):
        self.start('empty-revise')
        result=self.cli('teardown',self.state['id'])
        self.assertNotEqual(result.returncode,0)
        self.assertIn('allowed only after the run is done',self.last_output)
        self.assertTrue(Path(self.state['integrationWorktree']).exists())

    def test_teardown_refuses_a_dirty_completed_worktree(self):
        self.start()
        integration=Path(self.state['integrationWorktree'])
        marker=integration/'owner-note.txt'; marker.write_text('preserve me\n')
        result=self.cli('teardown',self.state['id'])
        self.assertNotEqual(result.returncode,0)
        self.assertIn('uncommitted files',self.last_output)
        self.assertTrue(marker.exists())
        self.assertEqual(self.git('rev-parse','--verify',self.state['branch']).returncode,0)

    def test_a_blocked_sandbox_stops_before_any_ticket_with_the_fix(self):
        self.start('sandbox-blocked')
        self.assertEqual(self.state['phase'],'stopped',self.last_output)
        self.assertIn('cannot commit',self.state['stopReason'])
        self.assertIn('danger-full-access',self.state['stopReason'])
        self.assertFalse(self.calls.exists() and self.records(),'no ticket may build before the probe passes')
        self.assertEqual(self.state['tickets']['01']['status'],'pending')

    def test_the_probe_passes_and_cleans_up_after_itself(self):
        writable=self.root/'cache'; writable.mkdir()
        self.start(writableDirs=[str(writable)])
        self.assertEqual(self.state['phase'],'done',self.last_output)
        self.assertIn('preflightAt',self.state)
        self.assertEqual(list(writable.iterdir()),[])
        self.assertFalse((self.run_path/'probe').exists())

    def test_unsandboxed_builders_skip_the_probe(self):
        self.start('sandbox-blocked',builder='claude')
        self.assertEqual(self.state['phase'],'done',self.last_output)
        self.assertFalse((self.run_path/'jobs/preflight').exists())

    def test_a_red_baseline_stops_before_any_ticket_unless_allowed(self):
        self.start(check='test -f behavior.txt')
        self.assertEqual(self.state['phase'],'stopped',self.last_output)
        self.assertIn('baseline check is red',self.state['stopReason'])
        self.assertFalse(self.calls.exists() and self.records())
        self.cli('resume',self.state['id'],'--allow-red-baseline')
        self.state=json.loads((self.run_path/'state.json').read_text())
        self.assertEqual(self.state['phase'],'done',self.last_output)

    def test_a_block_with_nothing_to_choose_is_a_setup_failure_not_a_decision(self):
        self.start('environment-blocked')
        self.assertEqual(self.state['phase'],'stopped',self.last_output)
        self.assertEqual(self.state['decisions'],{})
        self.assertEqual(self.state['tickets']['01']['status'],'failed')
        self.assertIn('not a decision',self.state['stopReason'])
        self.assertIn('index.lock',self.state['stopReason'])

    def test_pause_before_final_stops_after_the_last_ticket_then_resumes_into_it(self):
        self.start(pauseBeforeFinal=True)
        self.assertEqual(self.state['phase'],'stopped',self.last_output)
        self.assertIn('paused before the final phase',self.state['stopReason'])
        self.assertEqual(self.state['tickets']['01']['status'],'merged')
        self.assertFalse(any(r['final'] for r in self.records()),'the final phase ran before the pause')
        self.cli('resume',self.state['id'])
        state=json.loads((self.run_path/'state.json').read_text())
        self.assertEqual(state['phase'],'done',self.last_output)

    def test_an_owner_finding_on_a_merged_ticket_reaches_final_reconciliation(self):
        (self.feature/'issues/02-env.md').write_text('# 02: Env\n\n**Blocked by:** None\n\n**Status:** ready-for-agent\n\n- [ ] env.\n')
        self.start('environment-blocked-02')
        self.assertEqual(self.state['tickets']['01']['status'],'merged',self.last_output)
        self.assertEqual(self.state['phase'],'stopped',self.last_output)
        refused=self.cli('carry',self.state['id'],'02','x','p','f')
        self.assertNotEqual(refused.returncode,0)
        carried=self.cli('carry',self.state['id'],'01','behavior.txt','Errors are mapped per route','One shared error layer')
        self.assertEqual(carried.returncode,0,self.last_output)
        self.assertEqual(self.cli('drop',self.state['id'],'02','fixture').returncode,0,self.last_output)
        self.env['DUET_TEST_SCENARIO']=''
        self.cli('resume',self.state['id'])
        state=json.loads((self.run_path/'state.json').read_text())
        self.assertEqual(state['phase'],'done',self.last_output)
        builds=[r for r in self.records() if r['final'] and not r['review'] and not r['simplify']]
        self.assertTrue(any('OWNER-1' in r['prompt'] and 'One shared error layer' in r['prompt'] for r in builds), 'reconcile never saw the owner finding')

    def test_a_crashed_review_call_is_retried(self):
        self.start('review-crash-once',builder='claude')
        self.assertEqual(self.state['phase'],'done',self.last_output)
        self.assertTrue((self.run_path/'jobs/01/review-1-retry1').exists())

    def _interrupt(self,sig):
        self.env['DUET_TEST_SCENARIO']='slow-build'
        (self.repo/'.duet.json').write_text(json.dumps({'check':'true','parallel':1}))
        proc=subprocess.Popen([BUN,str(SUPERVISOR),'start','--spec',str(self.spec),'--builder','claude'],cwd=self.repo,env=self.env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)
        import time
        for _ in range(100):
            states=list((self.home/'runs').glob('*/state.json'))
            if states and json.loads(states[0].read_text())['tickets']['01']['status']=='building': break
            time.sleep(0.1)
        os.killpg(proc.pid,sig); proc.wait(timeout=10)
        self.run_path=states[0].parent
        self.state=json.loads(states[0].read_text())
        self.env['DUET_TEST_SCENARIO']=''

    def test_an_interrupted_run_is_recovered(self):
        self._interrupt(signal.SIGTERM)
        self.assertEqual(self.state['interrupted'],'SIGTERM')
        self.cli('recover')
        self.state=json.loads((self.run_path/'state.json').read_text())
        self.assertEqual(self.state['phase'],'done',self.last_output)
        self.assertNotIn('interrupted',self.state)

    def test_ctrl_c_is_the_owner_stopping_and_is_never_recovered(self):
        self._interrupt(signal.SIGINT)
        self.assertEqual(self.state['phase'],'stopped')
        self.cli('recover')
        self.state=json.loads((self.run_path/'state.json').read_text())
        self.assertEqual(self.state['phase'],'stopped')

    def test_recovery_gives_up_after_repeated_interruptions(self):
        self._interrupt(signal.SIGTERM)
        state=json.loads((self.run_path/'state.json').read_text()); state['recoveries']=3
        (self.run_path/'state.json').write_text(json.dumps(state))
        self.cli('recover')
        self.state=json.loads((self.run_path/'state.json').read_text())
        self.assertEqual(self.state['phase'],'stopped')
        self.assertIn('not resuming automatically',self.state['stopReason'])

    # ── leanness: fallow, size, trim, condense, squash, convergence ──

    def fake_npx(self, exits):
        npx=self.bin/'npx'; npx.write_text(FAKE_NPX); npx.chmod(0o755)
        self.env['DUET_TEST_FALLOW_EXITS']=exits
        return lambda: [json.loads(l) for l in (self.root/'npx-calls.jsonl').read_text().splitlines()]

    def test_a_fallow_exit_1_goes_back_to_the_builder_as_a_failed_check(self):
        calls=self.fake_npx('1,0')
        self.start(fallow=True)
        self.assertEqual(self.state['phase'],'done',self.last_output)
        audits=calls()
        self.assertEqual(audits[0]['args'],['--yes','fallow@3.52.0','audit','--base',self.base,'--quiet'])
        self.assertTrue(audits[0]['cache'].startswith(str(self.run_path)))
        self.assertTrue(any(a['args'][4]==self.state['baseSha'] for a in audits[1:]),'the final gate audits the whole branch')
        fixes=[r['prompt'] for r in self.records() if 'FIX ONLY THESE' in r['prompt']]
        self.assertEqual(len(fixes),1,self.last_output)
        self.assertIn('fallow@3.52.0 audit',fixes[0].split('FIX ONLY THESE')[1].split('DO NOT FIX')[0])

    def test_a_fallow_tool_error_is_logged_and_does_not_gate(self):
        calls=self.fake_npx('2')
        self.start(fallow='9.9.9')
        self.assertEqual(self.state['phase'],'done',self.last_output)
        self.assertIn('fallow@9.9.9',calls()[0]['args'])
        self.assertFalse([r for r in self.records() if 'FIX ONLY THESE' in r['prompt']])
        self.assertIn('fallow audit errored (exit 2)',(self.run_path/'events.jsonl').read_text())
        plan=self.cli('plan','--spec',str(self.spec),'--check','true')
        self.assertIn('fallow    9.9.9',plan.stdout)

    def test_branch_size_is_logged_after_each_merge_and_shown_in_status(self):
        (self.feature/'issues/02-other.md').write_text('# 02: Other\n\n**Blocked by:** 01\n\n**Status:** ready-for-agent\n')
        self.start('condense-none',sizeExclude=['padding.txt'])
        self.assertEqual(self.state['phase'],'done',self.last_output)
        self.assertEqual([(s['at'],s['lines'],s['delta']) for s in self.state['sizeLog']],[('ticket 01',1,1),('ticket 02',1,0)])
        self.assertIn('size: 1 net lines vs base',self.cli('status',self.state['id']).stdout)

    def trim_run(self, scenario, check='true'):
        self.start(scenario,check=check)
        self.assertEqual(self.state['phase'],'done',self.last_output)
        trims=[r for r in self.records() if r['trim']]
        self.assertEqual(len(trims),1,self.last_output)
        self.assertTrue(trims[0]['args'][0].endswith('claude'),'the trim is run by the agent that did not build')
        return self.git('show',self.state['branch']+':padding.txt').stdout, (self.run_path/'events.jsonl').read_text()

    def test_a_trim_that_shrinks_the_branch_is_kept(self):
        padding,events=self.trim_run('trim-shrinks')
        self.assertEqual(padding,'one\n')
        self.assertIn('trim kept: removed 2 net lines',events)
        second=[r for r in self.records() if r['review'] and not r['final']][1]
        self.assertEqual(second['prompt'].split('Head commit: ')[1].splitlines()[0],self.state['tickets']['01']['headSha'])

    def test_a_trim_that_grows_the_branch_is_discarded(self):
        padding,events=self.trim_run('trim-grows')
        self.assertEqual(padding,'a\nb\nc\n')
        self.assertIn('trim discarded: net lines 4 → 7, not smaller',events)

    def test_a_trim_that_turns_the_check_red_is_discarded(self):
        padding,events=self.trim_run('trim-red',check='test -f padding.txt || ! test -f behavior.txt')
        self.assertEqual(padding,'a\nb\nc\n')
        self.assertIn('trim discarded: check red',events)

    def test_condense_runs_as_the_non_builder_and_keeps_a_smaller_branch(self):
        self.start('condense-shrinks')
        self.assertEqual(self.state['phase'],'done',self.last_output)
        condense=[r for r in self.records() if r['simplify']]
        self.assertEqual(len(condense),1)
        self.assertTrue(condense[0]['args'][0].endswith('claude'),'codex built, so claude condenses')
        self.assertIn('ponytail-review',condense[0]['prompt'])
        self.assertEqual(self.git('show',self.state['branch']+':padding.txt').stdout,'one\n')
        self.assertIn('# Lean target',(self.run_path/'condense.md').read_text())
        self.assertEqual(len(list((self.run_path/'jobs/final').glob('check-*.log'))),0,'a kept condense is already the verified check')

    def test_a_failed_or_growing_condense_is_discarded_and_the_run_continues(self):
        for scenario,builder in (('simplify-failed','codex'),('simplify-cli-fails','claude')):
            self.start(scenario,builder=builder)
            self.assertEqual(self.state['phase'],'done',self.last_output)
            self.assertNotIn('simplify-note.txt',self.git('ls-tree','-r','--name-only',self.state['branch']).stdout)
            self.assertIn('condense discarded',(self.run_path/'events.jsonl').read_text())
            self.assertTrue(any(r['review'] and r['final'] for r in self.records()))
            shutil.rmtree(self.home/'runs'); self.calls.unlink()

    def migrations_base(self):
        (self.repo/'migrations').mkdir(); (self.repo/'migrations/0000_init.sql').write_text('init;\n')
        self.git('add','.'); self.git('commit','-qm','Base migration')

    def test_squash_leaves_exactly_one_new_migration(self):
        self.migrations_base()
        self.start('migrations',squashMigrations={'paths':['migrations'],'command':"printf 'squashed;\\n' > migrations/0001_{slug}.sql"})
        self.assertEqual(self.state['phase'],'done',self.last_output)
        added=self.git('diff','--name-only','--diff-filter=A',self.state['baseSha'],self.state['branch'],'--','migrations').stdout.split()
        self.assertEqual(added,['migrations/0001_feature.sql'])
        self.assertIn('init;',self.git('show',self.state['branch']+':migrations/0000_init.sql').stdout)
        self.assertIn("chore: squash this branch's migrations into one",self.git('log','--format=%s',self.state['branch']).stdout)

    def test_a_failing_squash_command_is_reset(self):
        self.migrations_base()
        self.start('migrations',squashMigrations={'paths':['migrations'],'command':'echo partial > migrations/x.sql; exit 3'})
        self.assertEqual(self.state['phase'],'done',self.last_output)
        added=self.git('diff','--name-only','--diff-filter=A',self.state['baseSha'],self.state['branch'],'--','migrations').stdout.split()
        self.assertEqual(added,['migrations/0001_a.sql','migrations/0002_b.sql'])
        self.assertIn('squash discarded: command exited 3',(self.run_path/'events.jsonl').read_text())

    def test_final_review_that_does_not_converge_stops(self):
        self.start('final-flat',maxRounds=5)
        self.assertEqual(self.state['phase'],'stopped',self.last_output)
        self.assertIn('final review not converging: 1, 1, 1',self.state['stopReason'])
        self.assertEqual(len([r for r in self.records() if r['review'] and r['final']]),3)

    # ── autopilot ──

    def jev(self, **kwargs):
        fake = FakeJev(**kwargs)
        self.addCleanup(fake.server.shutdown)
        self.env['TYPESAFE_API_KEY'] = 'test-key'; self.env['DUET_JEV_URL'] = fake.url
        return fake

    def second_ticket(self):
        (self.feature/'issues/02-other.md').write_text('# 02: Independent work\n\n**Blocked by:** None\n\n**Status:** ready-for-agent\n\n- [ ] behavior.txt contains implemented.\n')

    def test_autopilot_auto_accepts_a_low_jev_decision_and_keeps_going(self):
        self.jev(owner=0.1)
        (self.home/'config.json').write_text(json.dumps({'autopilot':True}))
        self.start('autopilot-decision', timeout=30)
        self.assertEqual(self.state['phase'],'done',self.last_output)
        d=self.state['decisions']['D-01']
        self.assertTrue(d['autoAccepted']); self.assertEqual(d['answer'],'A'); self.assertEqual(d['jev'],0.1)
        self.assertIn('auto-accepted',(self.run_path/'decisions/D-01.md').read_text())
        rebuild=[r['prompt'] for r in self.records() if not r['review'] and 'DECISIONS ANSWERED BY THE OWNER' in r['prompt']]
        self.assertEqual(len(rebuild),1,self.last_output)
        self.assertIn('D-01 Choose the empty-state copy: A (your recommendation, auto-accepted under autopilot)',rebuild[0])
        flags=(self.run_path/'flags.md').read_text()
        self.assertIn('D-01 (ticket 01) Choose the empty-state copy — Jev 10% likely',flags)

    def test_autopilot_stops_only_that_ticket_when_jev_rates_it_an_owner_call(self):
        self.jev(owner=0.6); self.second_ticket()
        self.start('autopilot-decision',flags=('--autopilot',),timeout=30)
        self.assertEqual(self.state['phase'],'stopped',self.last_output)
        self.assertEqual(self.state['tickets']['01']['status'],'needs_decision')
        self.assertEqual(self.state['tickets']['02']['status'],'merged','other tickets must continue')
        d=self.state['decisions']['D-01']
        self.assertNotIn('answer',d)
        self.assertIn('Jev rates it 60% likely an owner decision',d['autopilotStop'])
        self.assertIn('Autopilot stopped this ticket',(self.run_path/'decisions/D-01.md').read_text())

    def test_autopilot_hard_stop_categories_stop_whatever_jev_says(self):
        self.jev(owner=0.01)
        self.start('autopilot-hard',flags=('--autopilot',),timeout=30)
        self.assertEqual(self.state['tickets']['01']['status'],'needs_decision',self.last_output)
        d=self.state['decisions']['D-01']
        self.assertNotIn('answer',d)
        self.assertTrue(d['autopilotStop'].startswith('hard stop: it would spend real money'),d)

    def test_autopilot_never_auto_accepts_without_a_jev_score(self):
        for setup in ('no key','error'):
            if setup == 'error': self.jev(status=503)
            self.start('autopilot-decision',flags=('--autopilot',),timeout=30)
            self.assertEqual(self.state['tickets']['01']['status'],'needs_decision',self.last_output)
            d=self.state['decisions']['D-01']
            self.assertNotIn('answer',d)
            self.assertIn('Jev is unavailable',d['autopilotStop'])
            shutil.rmtree(self.home/'runs'); self.calls.unlink()

    def test_autopilot_fixes_jev_disputed_notes_and_publishes_an_unresolved_final_gate(self):
        jev=self.jev(blocks=0.95)
        self.start('medium',flags=('--autopilot',),timeout=60)
        self.assertEqual(self.state['phase'],'done',self.last_output)
        self.assertTrue(self.state['finalUnresolved'])
        fixes=[r['prompt'] for r in self.records() if not r['review'] and 'FIX ONLY THESE (1)' in r['prompt']]
        self.assertTrue(fixes,'a disputed medium must go back to the builder')
        self.assertIn('"id": "F1"',fixes[0].split('FIX ONLY THESE')[1].split('DO NOT FIX')[0])
        flags=(self.run_path/'flags.md').read_text()
        self.assertIn('The final review did not converge',flags)
        self.assertIn('F1 [medium] `behavior.txt` — Jev 95%',flags)
        self.assertTrue(all(r['model']=='jev-1.13.0' for r in jev.requests))

    def test_autopilot_files_deferred_notes_and_writes_the_flags_report(self):
        self.jev(owner=0.1, blocks=0.0)
        self.github_spec([gh_issue(3,'Implement behavior','- [ ] behavior.txt contains implemented.')],{})
        self.env['DUET_TEST_SCENARIO']='medium'
        (self.repo/'.duet.json').write_text(json.dumps({'check':'true','parallel':1,'pauseBeforeFinal':True}))
        self.cli('start','--spec','#2','--builder','codex','--autopilot',timeout=60)
        run_path=next((self.home/'runs').glob('*/state.json')).parent
        state=json.loads((run_path/'state.json').read_text())
        self.assertEqual(state['phase'],'done','pauseBeforeFinal is off under autopilot: '+self.last_output)
        self.assertFalse(state.get('finalUnresolved'))
        created=[c for c in self.gh_records() if c[:2]==['issue','create']]
        self.assertEqual([c[c.index('--title')+1] for c in created],['Hardening backlog: 03 Implement behavior — 1 review finding','Hardening backlog: whole branch — 1 review finding'])
        self.assertIn('- [ ] **F1** [medium] `behavior.txt`',created[0][created[0].index('--body')+1])
        flags_calls=[r for r in self.records() if r.get('flags')]
        self.assertEqual(len(flags_calls),1)
        self.assertIn('DEFERRED MEDIUM/LOW FINDINGS',flags_calls[0]['prompt'])
        flags=(run_path/'flags.md').read_text()
        for section in ('Fixture flags summary','1. **Check the auto-accepted copy choice** (D-01)','- Run the smoke against testnet','https://github.com/acme/widgets/issues/77'):
            self.assertIn(section,flags)

    def test_jev_replay_scores_the_decision_gate_against_owner_answers(self):
        self.jev(owner=0.1)
        run=self.home/'runs/2026-10-01-past-0001'; run.mkdir(parents=True)
        dec=lambda i,rec,ans: {'id':f'D-0{i}','ticket':'01','title':f'Choice {i}','question':'?','options':['A','B'],'recommendation':rec,'answer':ans}
        decisions={'D-01':dec(1,'Use A','yes'),'D-02':dec(2,'Use A','Use A, as recommended'),'D-03':dec(3,'Use A','No: use B, A breaks the API'),
                   'D-04':{**dec(4,'Use A','Use A'),'autoAccepted':True}}
        (run/'state.json').write_text(json.dumps({'id':run.name,'phase':'done','decisions':decisions}))
        (run/'events.jsonl').write_text('')
        out=subprocess.run([BUN,str(SUPERVISOR.with_name('jev-replay.ts')),'--decisions'],env={**self.env,'DUET_UNDER_TEST':str(SUPERVISOR)},text=True,capture_output=True,timeout=60)
        self.assertEqual(out.returncode,0,out.stderr)
        self.assertIn('3 owner-answered requests with a Jev score; 3 had a recommendation',out.stdout)
        self.assertIn('@0.3 (current): auto-accepts 3 (owner overrode 1), stops 0',out.stdout)
        self.assertIn('2026-10-01-past-0001/D-03 jev=0.10 "Choice 3"',out.stdout)
        self.assertIn('@0.1: auto-accepts 0 (owner overrode 0), stops 3 (owner just took the recommendation on 2); agrees with the owner on 1/3',out.stdout)

if __name__=='__main__':
    unittest.main(verbosity=2)
