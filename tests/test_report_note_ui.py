"""The optional "What went wrong?" box in Settings' "Send to the developer…" confirm
(app/ui/confirm_dialog.py's note, app/ui/settings_dialog.py)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest import mock

from app.services.report_drop import NOTE_MAX
from app.ui.confirm_dialog import NOTE_LIMIT, ConfirmDialog
from app.ui.settings_dialog import SettingsDialog
from app.ui.settings_pages_registry import PAGE_UPDATES
from tests.test_backup_dialog import DialogTestCase, FakeProwlarr, FakeShortcut


class NoteBoxTests(DialogTestCase):
    def ask(self, **extra: Any) -> ConfirmDialog:
        dialog = ConfirmDialog(
            self.root, title="Send?", text="It holds logs.", confirm="Send", **extra
        )
        self.keep(dialog)
        return dialog

    async def test_without_a_label_there_is_no_box(self) -> None:
        on_confirm = mock.Mock()
        dialog = self.ask(on_confirm=on_confirm)
        self.assertIsNone(dialog.note_box)
        self.assertEqual(dialog.note(), "")
        dialog.confirm()
        on_confirm.assert_called_once_with()

    async def test_what_was_typed_is_handed_over_trimmed(self) -> None:
        got = mock.Mock()
        dialog = self.ask(note_label="What went wrong? (optional)", on_confirm_note=got)
        assert dialog.note_box is not None
        dialog.note_box.insert("1.0", "  Plex won't connect\nsince today \n\n")
        dialog.confirm()
        got.assert_called_once_with("Plex won't connect\nsince today")

    async def test_nothing_typed_is_an_empty_note(self) -> None:
        got = mock.Mock()
        dialog = self.ask(note_label="What went wrong?", on_confirm_note=got)
        dialog.confirm()
        got.assert_called_once_with("")

    async def test_cancel_hands_over_nothing(self) -> None:
        got = mock.Mock()
        dialog = self.ask(note_label="What went wrong?", on_confirm_note=got)
        assert dialog.note_box is not None
        dialog.note_box.insert("1.0", "something")
        dialog.close()
        got.assert_not_called()

    async def test_a_note_never_goes_past_the_limit(self) -> None:
        got = mock.Mock()
        dialog = self.ask(note_label="What went wrong?", on_confirm_note=got)
        assert dialog.note_box is not None
        dialog.note_box.insert("1.0", "x" * (NOTE_LIMIT + 500))
        dialog._limit_note()  # what a key release or a paste does
        self.assertEqual(len(dialog.note_box.get("1.0", "end-1c")), NOTE_LIMIT)
        dialog.note_box.insert("end", "y" * 50)  # and if the trim were missed, confirm still cuts
        dialog.confirm()
        self.assertEqual(len(got.call_args.args[0]), NOTE_LIMIT)


    async def test_the_count_follows_the_text_and_warns_at_the_limit(self) -> None:
        dialog = self.ask(note_label="What went wrong?", on_confirm_note=mock.Mock())
        assert dialog.note_box is not None and dialog.note_count is not None
        self.assertEqual(dialog.note_count.cget("text"), f"0 / {NOTE_LIMIT}")
        dialog.note_box.insert("1.0", "hello")
        dialog._limit_note()
        self.assertEqual(dialog.note_count.cget("text"), f"5 / {NOTE_LIMIT}")
        calm = dialog.note_count.cget("text_color")
        dialog.note_box.insert("end", "x" * (NOTE_LIMIT + 10))
        dialog._limit_note()
        self.assertEqual(dialog.note_count.cget("text"), f"{NOTE_LIMIT} / {NOTE_LIMIT}")
        self.assertNotEqual(dialog.note_count.cget("text_color"), calm)


class SettingsSendTests(DialogTestCase):
    def dialog(self, drop: Any) -> SettingsDialog:
        dialog = SettingsDialog(
            self.root,
            self.settings(),
            search=mock.MagicMock(),
            station=mock.MagicMock(),
            updates=SimpleNamespace(current="2.1.0", previous_version=None),  # type: ignore[arg-type]
            torrent_app=mock.MagicMock(find=mock.AsyncMock(return_value=None)),
            discovery=mock.MagicMock(),
            prowlarr=FakeProwlarr(),  # type: ignore[arg-type]
            startup_shortcut=FakeShortcut(),
            problem_reports=mock.MagicMock(),
            report_drop=drop,
        )
        self.keep(dialog)
        return dialog

    async def send_with(self, typed: str) -> mock.MagicMock:
        """Open the confirm, type `typed` (if any), press Send; the fake drop that was sent to."""
        drop = mock.MagicMock()
        drop.cannot_send.return_value = None
        drop.send = mock.AsyncMock()
        dialog = self.dialog(drop)
        dialog.page(PAGE_UPDATES)
        assert dialog.send_button is not None
        dialog.send_button.invoke()
        asked = [w for w in dialog.winfo_children() if isinstance(w, ConfirmDialog)]
        self.assertEqual(len(asked), 1)
        assert asked[0].note_box is not None
        if typed:
            asked[0].note_box.insert("1.0", typed)
        asked[0].confirm()
        await self.settle()
        return drop

    async def test_the_note_reaches_the_report(self) -> None:
        drop = await self.send_with("No posters since the update")
        drop.send.assert_awaited_once_with(note="No posters since the update")

    async def test_sending_without_a_note_sends_an_empty_one(self) -> None:
        drop = await self.send_with("")
        drop.send.assert_awaited_once_with(note="")

    async def test_the_notes_limit_is_the_reports(self) -> None:
        self.assertEqual(NOTE_LIMIT, NOTE_MAX)
