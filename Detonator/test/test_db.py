import os
import unittest
from unittest.mock import MagicMock, patch

from detonator._db import make_db_connection, resolve_mongo_connection


class ResolveMongoConnectionTestCase(unittest.TestCase):
    def test_resolves_defaults_and_explicit_overrides(self):
        cases = (
            ('prod defaults', {'RUNTIME_ENV': 'PROD'}, ('mongogo', 'miner-mongodb', 27017)),
            ('test defaults', {'RUNTIME_ENV': 'TEST'}, ('mongogo-test', 'localhost', 27017)),
            ('dev defaults', {'RUNTIME_ENV': 'DEV'}, ('mongogo-test', 'localhost', 27017)),
            (
                'container overrides',
                {
                    'RUNTIME_ENV': 'TEST',
                    'MONGO_HOST': 'mongodb',
                    'MONGO_PORT': '27018',
                    'MONGO_DB': 'mongogo-test',
                },
                ('mongogo-test', 'mongodb', 27018),
            ),
        )

        for name, environ, expected in cases:
            with self.subTest(name=name):
                self.assertEqual(expected, resolve_mongo_connection(environ=environ))

    def test_rejects_invalid_environment_settings(self):
        cases = (
            ('runtime environment', {'RUNTIME_ENV': 'STAGING'}, 'Unsupported RUNTIME_ENV'),
            ('empty host', {'RUNTIME_ENV': 'PROD', 'MONGO_HOST': ''}, 'non-empty'),
            ('empty database', {'RUNTIME_ENV': 'PROD', 'MONGO_DB': ''}, 'non-empty'),
            ('non-integer port', {'RUNTIME_ENV': 'PROD', 'MONGO_PORT': 'abc'}, 'integer'),
            ('zero port', {'RUNTIME_ENV': 'PROD', 'MONGO_PORT': '0'}, 'between 1 and 65535'),
            ('large port', {'RUNTIME_ENV': 'PROD', 'MONGO_PORT': '65536'}, 'between 1 and 65535'),
            ('test production database', {'RUNTIME_ENV': 'TEST', 'MONGO_DB': 'mongogo'}, 'mongogo'),
            ('dev production database', {'RUNTIME_ENV': 'DEV', 'MONGO_DB': 'mongogo'}, 'mongogo'),
        )

        for name, environ, message in cases:
            with self.subTest(name=name):
                with self.assertRaisesRegex(ValueError, message):
                    resolve_mongo_connection(environ=environ)


class MakeDbConnectionTestCase(unittest.TestCase):
    @patch('detonator._db.disconnect')
    @patch('detonator._db.connect')
    @patch('detonator._db.get_db')
    @patch('detonator._db.get_connection')
    def test_reuses_healthy_alias_matching_resolved_target(
            self, get_connection, get_db, connect, disconnect):
        connection = MagicMock()
        connection.address = ('mongodb', 27018)
        get_connection.return_value = connection
        get_db.return_value.name = 'mongogo-test'

        with patch.dict(os.environ, {
            'RUNTIME_ENV': 'TEST',
            'MONGO_HOST': 'mongodb',
            'MONGO_PORT': '27018',
            'MONGO_DB': 'mongogo-test',
        }, clear=True):
            make_db_connection()

        connection.admin.command.assert_called_once_with('ping')
        connect.assert_not_called()
        disconnect.assert_not_called()

    @patch('detonator._db.disconnect')
    @patch('detonator._db.connect')
    @patch('detonator._db.get_db')
    @patch('detonator._db.get_connection')
    def test_reconnects_healthy_alias_with_wrong_target(
            self, get_connection, get_db, connect, disconnect):
        cases = (
            ('database', 'mongogo', ('mongodb', 27018)),
            ('host', 'mongogo-test', ('other-mongodb', 27018)),
        )

        for name, database_name, address in cases:
            with self.subTest(name=name):
                connection = MagicMock()
                connection.address = address
                get_connection.return_value = connection
                get_db.return_value.name = database_name
                connect.reset_mock()
                disconnect.reset_mock()

                with patch.dict(os.environ, {
                    'RUNTIME_ENV': 'TEST',
                    'MONGO_HOST': 'mongodb',
                    'MONGO_PORT': '27018',
                    'MONGO_DB': 'mongogo-test',
                }, clear=True):
                    make_db_connection()

                connection.admin.command.assert_called_once_with('ping')
                disconnect.assert_called_once_with(alias='default')
                connect.assert_called_once_with(
                    db='mongogo-test', host='mongodb', port=27018,
                    alias='default', uuidRepresentation='standard',
                    maxPoolSize=16, minPoolSize=8, connectTimeoutMS=30000,
                    socketTimeoutMS=60000, serverSelectionTimeoutMS=30000,
                    maxIdleTimeMS=300000, waitQueueTimeoutMS=30000,
                    heartbeatFrequencyMS=10000, retryWrites=True, retryReads=True,
                )


if __name__ == '__main__':
    unittest.main()
