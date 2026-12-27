import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from linkcheck.__main__ import main


class CommandLineTests(unittest.TestCase):
    def test_explicit_native_options_reach_application_and_server(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch('linkcheck.__main__.create_app') as create, \
                patch('linkcheck.__main__.serve') as serve:
            main(['--host', 'localhost', '--port', '8097', '--config-dir', folder])
            scheduler = create.return_value.extensions['linkcheck_automation']
            scheduler.start.assert_called_once_with()
            scheduler.stop.assert_called_once_with()
            config = create.call_args.args[0]
            self.assertEqual(config.config_dir, Path(folder).resolve())
            self.assertEqual(config.port, 8097)
            self.assertEqual(serve.call_args.kwargs['host'], 'localhost')
            self.assertEqual(serve.call_args.kwargs['port'], 8097)
            self.assertEqual(serve.call_args.kwargs['max_request_body_size'], 16 * 1024 * 1024 + 64 * 1024)

    def test_invalid_port_never_starts_server(self):
        with patch('linkcheck.__main__.serve') as serve, \
                patch('sys.stderr'), self.assertRaises(SystemExit) as stopped:
            main(['--port', '65536'])
        self.assertEqual(stopped.exception.code, 2)
        serve.assert_not_called()
