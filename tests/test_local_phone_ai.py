"""AI suggestion safety through the real fleet path; no phone or inference requests."""
from unittest.mock import patch
import unittest

from test_fleet import Fleet, FleetError, Tablet, obj, png
import base64


class Screen(Tablet):
    changed = False

    def request(self, method, payload):
        result = super().request(method, payload)
        if payload['name'] == 'phone_read_screen':
            import json
            record = json.loads(result['content'][0]['text'])
            return obj({**record,'package':'com.example.safefixture'})
        if payload['name'] == 'phone_take_screenshot' and self.changed:
            result['content'][0]['data'] = base64.b64encode(png(240,160)).decode()
        return result


class SuggestTests(unittest.TestCase):
    def setUp(self):
        self.a, self.b = Screen('a'), Screen('b')
        self.fleet = Fleet(['a','b'],lambda n:{'phone':self.a if n=='a' else self.b}, client_factory=lambda p,t:p['phone'])
        ai = patch('local_phone_ai.suggest', return_value={'action':'tap','x':500,'y':500,'label':'메모 열기'})
        ai.start()
        self.addCleanup(ai.stop)
        for n in ('a','b'):
            self.fleet.run(n,'frame',{'start':True})
            self.fleet.run(n,'arm')

    def proposal(self):
        return self.fleet.run('a','ai_propose',{'instruction':'메모 버튼 찾아줘'})['proposal']

    def test_suggest_does_not_tap_manual_approval_one_shot(self):
        p = self.proposal()
        self.assertEqual(self.a.counter,0)
        self.assertEqual((p['x'],p['y']),(60,40))
        self.assertTrue(self.fleet.run('a','ai_apply',{'id':p['id']})['accepted'])
        with self.assertRaises(FleetError):self.fleet.run('a','ai_apply',{'id':p['id']})
        self.assertEqual(self.a.counter,1)

    def test_different_device_changed_pixels_and_revocation_block_tap(self):
        p=self.proposal()
        with self.assertRaises(FleetError):self.fleet.run('b','ai_apply',{'id':p['id']})
        self.a.changed=True
        with self.assertRaisesRegex(FleetError,'화면이 바뀌어'):self.fleet.run('a','ai_apply',{'id':p['id']})
        self.fleet.run('a','frame',{'start':True});self.fleet.run('a','arm')
        p=self.proposal();self.fleet.run('a','stop')
        with self.assertRaises(FleetError):self.fleet.run('a','ai_apply',{'id':p['id']})
        self.assertEqual((self.a.counter,self.b.counter),(0,0))
