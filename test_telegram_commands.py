"""Offline tests for private Telegram watch commands and the delivered-message archive."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import telegram_commands as commands


class TelegramCommands(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = {"confirm": {"records": {
            "XAUUSD-123:A": {"state": "WAITING_FOR_CONFIRMATION", "setup": {"direction": "BUY"}},
            "XAUUSD-123:A-SH": {"state": "CONFIRMED_ENTRY", "setup": {"direction": "SELL"}},
        }}}
        self.sent, self.cleared = [], []

    def update(self, text, chat=1234, sender=1234, kind="private", bot=False):
        return {"update_id": 42, "message": {"chat": {"id": chat, "type": kind},
                                             "from": {"id": sender, "is_bot": bot}, "text": text}}

    async def send(self, text):
        self.sent.append(text)
        return True

    async def v6(self, symbol):
        self.cleared.append(("V6", symbol))
        return f"{symbol}: v6 scenarios cleared."

    async def v13(self, symbol):
        self.cleared.append(("V13", symbol))
        return f"{symbol}: V13 setups cleared."

    async def call(self, update, chat_id="1234"):
        await commands.handle(update, chat_id, self.root, self.v6, self.v13, self.send)

    async def test_authorization_and_cancellation(self):
        for update, chat in ((self.update('/anulo V6 XAUUSD', chat=999), '1234'),
                             (self.update('/anulo V6 XAUUSD', sender=999), '1234'),
                             (self.update('/anulo V6 XAUUSD', kind='group'), '1234'),
                             (self.update('/anulo V6 XAUUSD', bot=True), '1234'),
                             (self.update('/anulo V6 XAUUSD'), '@group')):
            await self.call(update, chat)
        assert not self.sent and not self.cleared
        await self.call(self.update('/anulo V6 XAUUSD'))
        await self.call(self.update('/anulo@mybot V13 btcusd'))
        assert self.cleared == [('V6', 'XAUUSD'), ('V13', 'BTCUSD')]
        assert all('MT5' in x for x in self.sent)
        await self.call(self.update('/anulo V6'))
        await self.call(self.update('/anulo V6 XAUUSD;BTCUSD'))
        assert len(self.cleared) == 2

    async def test_archive_exports_and_exact_id(self):
        parent, child = 'XAUUSD-123:A', 'XAUUSD-123:A-SH'
        assert not commands.archive_sent(self.root, 'XAUUSD without setup ID', 1)
        assert commands.archive_sent(self.root, f'Setup ID: {child}\nTP1', 1000)
        assert parent not in self.root['telegram_archive']
        assert commands.archive_sent(self.root, f'Setup ID: {parent}\nWAIT', 2000)
        assert commands.archive_sent(self.root, f'{parent} and {child}\nSL', 3000)
        await self.call(self.update('/eksporto ' + parent))
        export = '\n'.join(self.sent)
        assert 'WAIT' in export and 'SL' in export and 'TP1' not in export
        assert '1970-01-01' in export and 'dorëzuara' in export
        self.sent.clear()
        await self.call(self.update('/eksporto absent'))
        assert 'Nuk ka' in self.sent[0]
        self.sent.clear()
        await self.call(self.update('/setupet'))
        assert parent in self.sent[0] and child in self.sent[0]
        long = '😀' * 4000
        parts = commands.export_parts(parent, {parent: [{'at': 1, 'text': long}]})
        assert len(parts) > 2 and all(len(x.encode('utf-16-le')) // 2 < 4096 for x in parts)
        for i in range(100):
            commands.archive_sent(self.root, f'Setup ID: {parent} {i}', i + 4000)
        assert len(self.root['telegram_archive'][parent]) == commands.MAX_MESSAGES

    async def test_watch_lists_only_active_and_separates_followups(self):
        self.root.update({
            'v6': {'watches': {'XAUUSD': {'id': 'XAUUSD-123', 'scenarios': [
                {'slot': 'A', 'side': 'LONG', 'status': 'touched', 'zone': [2000, 2004]},
                {'slot': 'B', 'side': 'SHORT', 'status': 'invalidated', 'zone': [2010, 2014]}]}}},
            'v13': {'setups': [{'id': 'BTCUSD-456', 'symbol': 'BTCUSD', 'side': 'SELL', 'status': 'waiting',
                               'zone': [100, 102], 'factory': True},
                              {'id': 'EURUSD-789', 'symbol': 'EURUSD', 'side': 'BUY', 'status': 'expired'}]},
            'setups': {'XAGUSD': {'side': 'buy', 'zone_low': 10, 'zone_high': 11}},
            'v11_alarms': {'US30': {'plans': [{'side': 'BUY'}]}},
        })
        records = self.root['confirm']['records']
        records['XAUUSD-123:A']['decision'] = 'WAIT'
        records['XAUUSD-123:A-SH']['follow'] = {'mode': 'trade'}
        records['CANCELLED'] = {'state': 'CANCELLED', 'setup': {}}
        cfg = SimpleNamespace(enabled=True, mode='live')
        with patch.object(commands, 'settings', return_value=cfg):
            await self.call(self.update('/watch', chat=999))
            assert not self.sent
            await self.call(self.update('/watch'))
        text = ''.join(self.sent)
        assert all(x in text for x in ('XAUUSD-123:A', 'touched', 'V13-BTCUSD-456', 'BTCUSD',
                                       'XAGUSD', 'US30', 'WAIT', 'trade pas ENTER NOW',
                                       'sinjal hyrjeje'))
        assert 'CANCELLED' not in text and 'XAUUSD-123:B' not in text and 'EURUSD' not in text
        assert not self.cleared
        self.sent.clear()
        with patch.object(commands, 'settings', return_value=SimpleNamespace(enabled=False, mode='live')):
            await self.call(self.update('/ndjekja'))
        assert 'OFF — të ruajtura, nuk po vlerësohen' in ''.join(self.sent)
        empty = ''.join(commands.watch_parts({}, cfg))
        assert 'Asnjë watch' in empty
        many = {'v6': {'watches': {f'ASSET{i}': {'id': f'ASSET{i}-1', 'scenarios': [
            {'slot': 'A', 'status': 'waiting', 'side': 'BUY', 'zone': [1, 2]}]} for i in range(100)}}}
        parts = commands.watch_parts(many, cfg)
        assert len(parts) > 1 and all(len(p.encode('utf-16-le')) // 2 < 4096 for p in parts)
        assert 'ASSET99-1:A' in ''.join(parts)

    async def test_poll_ignores_old_updates_and_saves_offset(self):
        calls, saved = [], []
        def fetch(token, offset, timeout=20):
            calls.append(offset)
            if len(calls) == 1:
                return [dict(self.update('/anulo V6 XAUUSD'), update_id=10)]
            if len(calls) == 2:
                return [dict(self.update('/anulo V13 BTCUSD'), update_id=11)]
            raise asyncio.CancelledError()
        with patch.object(commands, 'fetch_updates', fetch):
            with self.assertRaises(asyncio.CancelledError):
                await commands.poll(self.root, lambda: 'token', lambda: '1234',
                                    lambda: saved.append(self.root['telegram_update_offset']),
                                    self.v6, self.v13, self.send)
        assert calls == [-1, 11, 12] and saved == [11, 12]
        assert self.cleared == [('V13', 'BTCUSD')]


if __name__ == '__main__':
    unittest.main()
