"""Send a Windows toast through the registered Windows PowerShell app."""

from base64 import b64encode
import json
import os
from pathlib import Path
from queue import Empty, Queue
import subprocess
from threading import Thread
from urllib.parse import urlsplit

SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$null = [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime]
$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
$notifier = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app)
while ($null -ne ($line = [Console]::ReadLine())) {
    try {
        $data = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($line)) | ConvertFrom-Json
        $xml = [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom, ContentType=WindowsRuntime]::new()
        $xml.LoadXml('<toast><visual><binding template="ToastGeneric"><text/><text/><text/></binding></visual></toast>')
        if ($data.url) {
            $xml.DocumentElement.SetAttribute('activationType', 'protocol')
            $xml.DocumentElement.SetAttribute('launch', [string]$data.url)
        }
        $nodes = $xml.GetElementsByTagName('text')
        for ($i = 0; $i -lt 3; $i++) { $nodes.Item($i).InnerText = [string]$data.lines[$i] }
        $toast = [Windows.UI.Notifications.ToastNotification, Windows.UI.Notifications, ContentType=WindowsRuntime]::new($xml)
        $notifier.Show($toast)
        [Console]::WriteLine('ok')
    } catch {
        [Console]::WriteLine('error')
    }
}
"""


class WindowsNotifier:
    def __init__(self):
        self.process = None
        self.responses = None

    def start(self):
        if self.process is not None and self.process.poll() is None:
            return
        self.close()
        command = b64encode(SCRIPT.encode("utf-16-le")).decode("ascii")
        system = Path(os.environ.get("SystemRoot", r"C:\Windows"))
        powershell = system / "System32/WindowsPowerShell/v1.0/powershell.exe"
        self.process = subprocess.Popen(
            [str(powershell), "-NoProfile", "-NonInteractive", "-EncodedCommand", command],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        self.responses = Queue()
        Thread(target=self.read_responses, args=(self.process.stdout, self.responses), daemon=True).start()

    @staticmethod
    def read_responses(stream, responses):
        with stream:
            for line in stream:
                responses.put(line.strip())
        responses.put(None)

    def send(self, title, summary, url=None):
        parsed = urlsplit(url or "")
        if parsed.scheme != "https" or parsed.netloc != "gall.dcinside.com":
            url = None
        payload = json.dumps({"url": url, "lines": ["DCInside AI 관리자", title, summary]}, ensure_ascii=False)
        try:
            self.start()
            self.process.stdin.write(b64encode(payload.encode("utf-8")) + b"\n")
            self.process.stdin.flush()
            return self.responses.get(timeout=5) == b"ok"
        except (OSError, Empty):
            self.close()
            return False

    def close(self):
        if self.process is None:
            return
        try:
            self.process.stdin.close()
        except OSError:
            pass
        try:
            self.process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self.process = None
