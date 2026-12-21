import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from coordination.inbox import BASE, receive

ROW = dict(number=12, user={'id':206410576}, state='open', title='[Hub] رسالة للغرفة',
           created_at='2026-01-01T11:22:33Z', html_url=BASE+'12', body='كيف نختبر؟')


class Inbox(unittest.TestCase):
    def test_repeat_and_reply(self):
        with TemporaryDirectory() as d:
            root = Path(d)
            path, = receive([ROW, ROW], root)
            self.assertEqual(list(receive([ROW], root)), [])
            second = dict(ROW, number=13, html_url=BASE+'13', created_at='2026-01-02T11:22:33Z',
                          body='وماذا بعد؟\r\n\r\n<!-- reply:'+path.stem+' -->')
            reply, = receive([second], root)
            self.assertEqual(json.loads(reply.read_text())['reply_to'], path.stem)

    def test_reject(self):
        with TemporaryDirectory() as d:
            for updates in [dict(user={'id':2}), dict(pull_request={}), dict(html_url='wrong'),
                            dict(body='a'*241), dict(body='github_pat_'+'a'*40), dict(body=' '),
                            dict(body='hi\n\n<!-- reply:unknown -->'), dict(state='closed')]:
                self.assertFalse(list(receive([dict(ROW, **updates)], Path(d))))
