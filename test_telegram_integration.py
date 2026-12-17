"""Tests for Telegram send/archive integration, without making network requests."""
import asyncio
import os
import tempfile
from unittest.mock import patch

os.environ['DATA_DIR'] = tempfile.mkdtemp()
import main  # noqa: E402


async def run():
    sid = 'XAUUSD-123:A'
    root = {'confirm': {'records': {sid: {'state': 'WAITING_FOR_CONFIRMATION', 'setup': {'direction': 'BUY'}}}}}
    sent, saved = [], []
    class Response:
        def close(self):
            pass
    def urlopen(req, timeout):
        sent.append(req.data)
        return Response()
    with patch.object(main, 'state', root), patch.object(main, 'save', lambda: saved.append(True)), \
         patch.object(main.urllib.request, 'urlopen', urlopen), \
         patch.dict(os.environ, {'TELEGRAM_BOT_TOKEN': 'token', 'TELEGRAM_CHAT_ID': '1234'}):
        assert await main.telegram(f'Setup ID: {sid}\nWAIT')
        assert len(root['telegram_archive'][sid]) == 1 and len(saved) == 1
        assert await main.telegram_reply(f'EKSPORT {sid}\nWAIT')
        assert len(root['telegram_archive'][sid]) == 1 and len(saved) == 1
        async def immediate(_):
            pass
        with patch.object(main.urllib.request, 'urlopen', side_effect=OSError('offline')), \
             patch.object(main.asyncio, 'sleep', immediate):
            assert not await main.telegram(f'Setup ID: {sid}\nNOT SENT')
        assert len(root['telegram_archive'][sid]) == 1
    print('telegram integration checks passed')


if __name__ == '__main__':
    asyncio.run(run())
