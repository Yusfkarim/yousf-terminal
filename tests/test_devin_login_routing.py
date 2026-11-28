"""Regression checks for Devin's desktop OAuth association."""
from pathlib import Path
import unittest
ROOT=Path(__file__).resolve().parents[1]
class DevinLoginRouting(unittest.TestCase):
    def test_auth_uses_browser_and_callback_uses_devin(self):
        script=(ROOT/'devin-start.sh').read_text()
        self.assertIn('xdg-mime default devin-login-browser.desktop x-scheme-handler/http x-scheme-handler/https text/html',script)
        self.assertIn('xdg-mime default devin-desktop.UrlHandler.desktop x-scheme-handler/devin x-scheme-handler/windsurf',script)
        browser=(ROOT/'devin-login-browser.desktop').read_text()
        self.assertIn('Exec=/usr/bin/chromium ',browser)
        self.assertNotIn('chatgpt',browser.lower())
        self.assertIn('COPY devin-login-browser.desktop /usr/share/applications/devin-login-browser.desktop',(ROOT/'Dockerfile').read_text())
if __name__=='__main__':unittest.main()
