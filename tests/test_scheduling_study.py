import copy
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from campaign import export_results, read_cases
from campaign_common import digest
from run_scheduling_study import validate_plan, run
from report_scheduling_study import collect, report
from make_scheduling_study import make_plan


class StudyTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == 'linux', 'Executor requires Linux')
    def test_driver_runs_in_sequence_and_does_not_repeat_completed_trials(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            project=Path(__file__).resolve().parents[1]
            wrapper=("import sys,runpy\n"
                     f"sys.argv.extend(['--evaluator',{str(project/'tests/fixture_evaluator.py')!r}])\n"
                     f"runpy.run_path({str(project/'run_campaign.py')!r},run_name='__main__')\n")
            (root/'run_campaign.py').write_text(wrapper)
            plan={'schema_version':1,'cpus':sorted(os.sched_getaffinity(0))[:2],
                  'case_timeout':5,'campaign_timeout':15,
                  'workloads':{'ordered':{'cases':[{'id':'a','parameters':{
                      'numerics':{'threads':1},'geometry':{'rail_width_mm':2},'delay':0.1}}]}},
                  'trials':[{'id':f'r{i}','order':'ordered','strategy':s,'workers':2,'threads':1,'repeat':1}
                            for i,s in enumerate(('static-block','dynamic'))]}
            path=root/'input-plan.json';path.write_text(json.dumps(plan));output=root/'out'
            with patch('run_scheduling_study.ROOT',root):
                self.assertEqual(run(path,output),0)
                before=(output/'r0/state.json').read_bytes()
                finished=json.loads((output/'study-status.json').read_text())['finished_at']
                self.assertEqual(run(path,output,resume=True),0)
                self.assertEqual((output/'r0/state.json').read_bytes(),before)
                self.assertEqual(json.loads((output/'study-status.json').read_text())['finished_at'],finished)
            collect(output)

    @unittest.skipUnless(sys.platform == 'linux', 'Executor requires Linux')
    def test_driver_timeout_stops_and_retains_partial_measurement(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);project=Path(__file__).resolve().parents[1]
            (root/'run_campaign.py').write_text("import sys,runpy\n"
                f"sys.argv.extend(['--evaluator',{str(project/'tests/fixture_evaluator.py')!r}])\n"
                f"runpy.run_path({str(project/'run_campaign.py')!r},run_name='__main__')\n")
            plan={'schema_version':1,'cpus':sorted(os.sched_getaffinity(0))[:1],
                  'case_timeout':20,'campaign_timeout':1,
                  'workloads':{'ordered':{'cases':[{'id':'a','parameters':{
                      'numerics':{'threads':1},'geometry':{'rail_width_mm':2},'delay':10}}]}},
                  'trials':[{'id':'r0','order':'ordered','strategy':'dynamic','workers':1,'threads':1,'repeat':1}]}
            path=root/'input-plan.json';path.write_text(json.dumps(plan));output=root/'out'
            with patch('run_scheduling_study.ROOT',root):
                self.assertEqual(run(path,output),124)
                with self.assertRaisesRegex(ValueError,'Unfinished trial'):run(path,output,resume=True)
            state=json.loads((output/'r0/state.json').read_text())
            self.assertEqual(state['status'],'interrupted')
            self.assertFalse(any(t['status']=='running' for t in state['tasks']))

    def test_generator_preserves_workload_and_counterbalances_policy_order(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            state={'status':'completed','resume_count':0,'settings':{'cpus':[0,1,2,3]},
                   'tasks':[{'id':f'geometry{i}','parameters':{'numerics':{'threads':1}},
                             'attempts':[{'wall_seconds':duration}]} for i,duration in enumerate((3,9,5))]}
            (root/'state.json').write_text(json.dumps(state))
            plan=make_plan(root,4,workers=4,threads=1,resource_threads=(2,))
            validate_plan(plan)
            self.assertEqual(len(plan['trials']),26)
            half=len(plan['trials'])//2
            keys=lambda t:tuple(t[k] for k in ('order','strategy','workers','threads'))
            self.assertEqual([keys(t) for t in plan['trials'][:half]],
                             list(reversed([keys(t) for t in plan['trials'][half:]])))
            self.assertEqual([len(w['cases']) for w in plan['workloads'].values()],[12]*3)

    def fixture(self, root):
        cases = [{'id': f'case{i}', 'parameters': {'numerics': {'threads': 1},
                  'geometry': {'rail_width_mm': 2.0}}} for i in range(2)]
        plan = {'schema_version': 1, 'cpus': [0, 1], 'case_timeout': 10,
                'campaign_timeout': 30, 'workloads': {'ordered': {'cases': cases}},
                'trials': [{'id': f'r{i}', 'order': 'ordered', 'strategy': policy,
                            'workers': workers, 'threads': threads, 'repeat': 1}
                           for i,(policy,workers,threads) in enumerate([
                               ('static-block',2,1), ('dynamic',2,1), ('dynamic',1,2)])]}
        (root/'plan.json').write_text(json.dumps(plan))
        workload = root/'workload-ordered.json'
        workload.write_text(json.dumps({'schema_version':1, 'cases': cases}))
        records=[]
        for index,trial in enumerate(plan['trials']):
            path=root/trial['id'];path.mkdir()
            _, inputs=read_cases(workload,trial['threads'])
            settings={k:trial[k] for k in ('workers','threads','strategy')}
            settings.update(cpus=[0,1],cpu_budget=2,case_timeout=10,reference_timeout=10,
                            silicon_timeout=10,pipeline_sha256={'solver':'fixed'})
            start=100*index
            tasks=[{**c,'queued_at':start,'status':'completed','attempts':[
                {'status':'completed','dispatched_at':start,'started_at':start,
                 'ended_at':start+5,'wall_seconds':5,'cpu_seconds':4,'objective':3.0,
                 'slot':i%trial['workers'],'cpus':[0]}]} for i,c in enumerate(inputs)]
            state={'tasks':tasks,'settings':settings,'host':'test','resume_count':0,
                   'started_at':start,'finished_at':start+10,'status':'completed',
                   'label':'fixture','comparison_key':digest(inputs)}
            (path/'state.json').write_text(json.dumps(state));export_results(path,state)
            records.append({'id':trial['id'],'exit_code':0,'started_at':start,'ended_at':start+10})
        (root/'study-status.json').write_text(json.dumps({'status':'completed','records':records}))
        return plan

    def test_plan_rejects_budget_and_changed_workload(self):
        with tempfile.TemporaryDirectory() as d:
            plan=self.fixture(Path(d));validate_plan(plan)
            bad=copy.deepcopy(plan);bad['trials'][0]['threads']=2
            with self.assertRaisesRegex(ValueError,'CPU budget'):validate_plan(bad)
            bad=copy.deepcopy(plan);bad['workloads']['changed']=copy.deepcopy(bad['workloads']['ordered'])
            bad['workloads']['changed']['cases'][0]['parameters']['geometry']['rail_width_mm']=3
            with self.assertRaisesRegex(ValueError,'multiset'):validate_plan(bad)

    def test_report_accepts_resource_change_but_rejects_solver_change_and_overlap(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);self.fixture(root);collect(root)
            status_path=root/'study-status.json';status=json.loads(status_path.read_text())
            original=copy.deepcopy(status);status['records'][1]['started_at']=1
            status_path.write_text(json.dumps(status))
            with self.assertRaisesRegex(ValueError,'overlapped'):collect(root)
            status_path.write_text(json.dumps(original))
            for name in ('summary.json','state.json'):
                path=root/'r2'/name;value=json.loads(path.read_text())
                value['settings']['pipeline_sha256']['solver']='changed';path.write_text(json.dumps(value))
            with self.assertRaisesRegex(ValueError,'changed between trials'):collect(root)

    def test_report_rejects_incomplete_study_and_changed_plan_input(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);plan=self.fixture(root)
            path=root/'study-status.json';status=json.loads(path.read_text());status['records'].pop()
            path.write_text(json.dumps(status))
            with self.assertRaisesRegex(ValueError,'incomplete'):collect(root)
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);plan=self.fixture(root)
            plan['workloads']['ordered']['cases'][0]['parameters']['geometry']['rail_width_mm']=5
            (root/'plan.json').write_text(json.dumps(plan))
            with self.assertRaisesRegex(ValueError,'inputs differ'):collect(root)

    def test_drift_needs_explicit_override_and_stays_failed(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);self.fixture(root)
            path=root/'r2/results.csv';path.write_text(path.read_text().replace('3.0','3.1'))
            with self.assertRaisesRegex(ValueError,'objective check failed'):report(root,root/'report')
            result=report(root,root/'report',allow_drift=True)
            self.assertFalse(result['objective_check']['passed'])
            self.assertEqual(result['total_evaluations'],6)
