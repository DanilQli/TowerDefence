"""Read-only routing and authentication tests, no external Firebase or database."""
import asyncio
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'Server'))
import pvp_server as server
import chat_store

class Req:
    def __init__(self, path, token=''):
        self.path = path
        self.headers = {'Authorization': 'Bearer ' + token} if token else {}

class ClanReadRoutesTests(unittest.TestCase):
    def call(self, req):
        return asyncio.run(server.process_request(None, req))

    def test_missing_and_invalid_token(self):
        self.assertEqual(self.call(Req('/api/clan/my')).status_code, 401)
        async def rejected(_token):
            return {'error': 'invalid'}
        with patch.object(server, 'verify_firebase_token', rejected):
            self.assertEqual(self.call(Req('/api/clan/my', 'bad')).status_code, 401)

    def test_authenticated_user_cannot_select_another_uid(self):
        async def verified(_token):
            return {'uid': 'actual-user'}
        with patch.object(server, 'verify_firebase_token', verified), patch.object(chat_store, 'clan_my', return_value={'clan': None}) as lookup:
            response = self.call(Req('/api/clan/my?uid=someone-else', 'test-token'))
            self.assertEqual(response.status_code, 200)
            self.assertTrue(json.loads(response.body)['ok'])
            lookup.assert_called_once_with('actual-user')

    def test_search_query_and_privacy(self):
        async def verified(_token):
            return {'uid': 'actual-user'}
        with patch.object(server, 'verify_firebase_token', verified), patch.object(chat_store, 'clan_search', return_value=[]) as search:
            response = self.call(Req('/api/clan/search?q=Alpha%20Beta', 'test-token'))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers['Cache-Control'], 'no-store')
            search.assert_called_once_with('Alpha Beta', '', '', -1)

    def test_storage_failure_has_no_details(self):
        async def verified(_token):
            return {'uid': 'actual-user'}
        with patch.object(server, 'verify_firebase_token', verified), patch.object(chat_store, 'clan_my', side_effect=RuntimeError('private information')):
            response = self.call(Req('/api/clan/my', 'test-token'))
            self.assertEqual(response.status_code, 500)
            self.assertNotIn(b'private information', response.body)

if __name__ == '__main__':
    unittest.main()
