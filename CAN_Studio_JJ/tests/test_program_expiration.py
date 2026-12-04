import unittest
from datetime import date
from unittest.mock import MagicMock, patch

import main


class ProgramExpirationTests(unittest.TestCase):
    def test_before_and_on_last_day_are_allowed_without_warning(self):
        with patch.object(main, 'PROGRAM_EXPIRATION_DATE', '01352897'), \
                patch.object(main, 'show_program_unavailable_dialog') as warning:
            self.assertTrue(main.check_program_expiration(date(2026, 10, 14)))
            self.assertTrue(main.check_program_expiration(date(2026, 10, 15)))
            warning.assert_not_called()

    def test_day_after_expiration_shows_launch_failure(self):
        with patch.object(main, 'PROGRAM_EXPIRATION_DATE', '01352897'), \
                patch.object(main, 'show_program_unavailable_dialog') as warning:
            self.assertFalse(main.check_program_expiration(date(2026, 10, 16)))
            warning.assert_called_once_with()

    def test_invalid_settings_are_rejected(self):
        for value in ('01352586', '1352897', '0x01352897', '0135289G', '00000000', 'FFFFFFFF', '', None):
            with self.subTest(value=value), \
                    patch.object(main, 'PROGRAM_EXPIRATION_DATE', value), \
                    patch.object(main, 'show_program_unavailable_dialog') as warning:
                self.assertFalse(main.check_program_expiration(date(2026, 10, 14)))
                warning.assert_called_once()

    def test_default_check_uses_local_system_date(self):
        with patch.object(main, 'PROGRAM_EXPIRATION_DATE', '01352897'), \
                patch.object(main, 'date') as clock, \
                patch.object(main, 'show_program_unavailable_dialog'):
            clock.today.return_value = date(2026, 10, 16)
            self.assertFalse(main.check_program_expiration())
            clock.today.assert_called_once_with()


class ProgramUnavailableDialogTests(unittest.TestCase):
    message = 'The application could not be started.'

    def test_windows_uses_native_error_dialog(self):
        windows = MagicMock()
        windows.user32.MessageBoxW.return_value = 1
        with patch.object(main.platform, 'system', return_value='Windows'), \
                patch.object(main.ctypes, 'windll', windows, create=True), \
                patch.object(main.QMessageBox, 'critical') as fallback:
            main.show_program_unavailable_dialog()
            windows.user32.MessageBoxW.assert_called_once_with(
                None, self.message, 'CAN Studio', 0x00000010)
            fallback.assert_not_called()

    def test_native_failure_falls_back_to_qt(self):
        for failure in (0, OSError('Native dialog unavailable')):
            with self.subTest(failure=failure):
                windows = MagicMock()
                if isinstance(failure, OSError):
                    windows.user32.MessageBoxW.side_effect = failure
                else:
                    windows.user32.MessageBoxW.return_value = failure
                with patch.object(main.platform, 'system', return_value='Windows'), \
                        patch.object(main.ctypes, 'windll', windows, create=True), \
                        patch.object(main.QMessageBox, 'critical') as fallback:
                    main.show_program_unavailable_dialog()
                    fallback.assert_called_once_with(None, 'CAN Studio', self.message)

    def test_other_platforms_use_qt(self):
        with patch.object(main.platform, 'system', return_value='Linux'), \
                patch.object(main.QMessageBox, 'critical') as fallback:
            main.show_program_unavailable_dialog()
            fallback.assert_called_once_with(None, 'CAN Studio', self.message)


if __name__ == '__main__':
    unittest.main()
