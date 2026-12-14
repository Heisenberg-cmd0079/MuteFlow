from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
import psutil
import win32event
from utils.LoggerUtil import LoggerUtil
from utils.StrayUtil import StrayUtil
from utils.ThreadUtil import ThreadUtil
from utils.ConfigUtil import ConfigUtil

class StartupTests(unittest.TestCase):
    def test_tray_reuses_manager(self):
        event=win32event.CreateEvent(None, False, False, None)
        with patch('utils.StrayUtil.win32event.OpenEvent',return_value=event), patch('utils.StrayUtil.win32api.CloseHandle'), patch('utils.StrayUtil.subprocess.Popen') as launch:
            StrayUtil.open_manager(Mock())
            self.assertEqual(win32event.WaitForSingleObject(event,0),0)
            launch.assert_not_called()
        event.Close()

    def test_expired_session_does_not_spam_log(self):
        stale=Mock()
        stale.Process.name.side_effect=psutil.NoSuchProcess(123)
        live=Mock()
        live.Process.name.return_value='Demo.exe'
        scanner=ThreadUtil(None,Mock(),threading.Event(),Mock())
        scanner.recovered=True
        scanner.config_util.has_process.return_value=False
        with patch('utils.ThreadUtil.get_all_audio_sessions',return_value=[stale,live]):
            scanner.start_audio_control_threads()
        scanner.logger.warning.assert_not_called()
        scanner.config_util.has_process.assert_called_once_with('Demo.exe')

    def test_log_retention_ignores_other_files(self):
        with tempfile.TemporaryDirectory() as d:
            for n in ('20261214001010.log','20261214001011.log','manager.log','supervisor.log','native-crash.log'):
                Path(d,n).touch()
            LoggerUtil._delete_old_log_files(Mock(log_dir=d,max_log_files=1))
            self.assertEqual({p.name for p in Path(d).iterdir()},{'20261214001011.log','manager.log','supervisor.log','native-crash.log'})

    def test_incomplete_config_is_preserved(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d,'config.yaml')
            path.write_text('processes: {}')
            cfg=ConfigUtil.__new__(ConfigUtil)
            cfg.config_file=str(path)
            cfg.default_config_path='resource/default_config.yaml'
            with self.assertRaises(ValueError): cfg._read()
            self.assertEqual(path.read_text(),'processes: {}')
