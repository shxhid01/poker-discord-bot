import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord

import bot
from banking import ReviewAction
from ledger import Ledger


def member(uid, *, is_bot=False):
    return SimpleNamespace(id=uid, bot=is_bot, mention=f"<@{uid}>", display_name=f"Player {uid}")


class DiscordTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = Ledger(":memory:")
        self.addCleanup(self.db.db.close)
        self.dm = AsyncMock()
        self.server = SimpleNamespace(
            name="Poker Club", fetch_member=AsyncMock(), get_channel_or_thread=Mock()
        )
        self.client = SimpleNamespace(
            ledger=self.db,
            create_dm=AsyncMock(return_value=self.dm),
            get_guild=Mock(return_value=self.server),
        )

    def interaction(self, uid, *, guild=1, channel=111):
        i = Mock(spec=discord.Interaction)
        i.user = member(uid)
        i.guild_id = guild
        i.guild = self.server if guild else None
        i.channel_id = channel
        i.permissions = SimpleNamespace(manage_guild=uid == 20)
        i.channel = Mock()
        i.channel.permissions_for.return_value.view_channel = True
        i.client = self.client
        i.response = Mock(spec=discord.InteractionResponse)
        i.response.is_done.side_effect = lambda: any(
            method.await_count
            for method in (i.response.defer, i.response.send_message, i.response.edit_message)
        )
        i.followup = AsyncMock()
        return i

    def open(self):
        t = self.db.start(1, 111, 20, 30)
        self.db.accept(1, t.id, 30)
        return t.id

    def message(self, i):
        embed = i.response.send_message.await_args.kwargs["embed"]
        return embed.title + " " + embed.description

    def view(self, i):
        return i.response.send_message.await_args.kwargs["view"]

    async def test_declare_dm_approval_and_reports(self):
        i = self.interaction(20)
        await bot.start.callback(i, member(30))
        self.assertIn("<@30>", self.message(i))
        i = self.interaction(30)
        await bot.accept.callback(i)
        self.assertIn("is open", self.message(i))

        i = self.interaction(40)
        await bot.buyin.callback(i, "25.5")
        self.assertTrue(i.response.send_message.await_args.kwargs["ephemeral"])
        self.assertIn("<@30>", self.message(i))
        self.assertIn("$25.50", self.message(i))
        self.assertEqual(self.db.requests(1), [])
        prompt = self.view(i)
        sent = self.interaction(40)
        await prompt.sent.callback(sent)
        self.assertTrue(prompt.is_finished())
        sent.response.edit_message.assert_awaited_once()
        self.assertEqual(self.db.balance(1), 0)
        self.assertEqual(self.client.create_dm.await_args.args[0].id, 30)
        self.assertIn("$25.50", self.dm.send.await_args.kwargs["embed"].description)
        receipt = self.dm.send.await_args.kwargs["view"]
        self.assertTrue(receipt.is_persistent())
        button = receipt.children[0].item
        self.assertEqual(button.label, "Approve receipt")

        # Rebuild the dynamic button from only its serialized ID, as after a restart.
        dm = self.interaction(30, guild=None, channel=999)
        action = await ReviewAction.from_custom_id(
            dm, button, receipt.children[0].template.fullmatch(button.custom_id)
        )
        await action.callback(dm)
        self.server.fetch_member.assert_awaited_once_with(30)
        dm.edit_original_response.assert_awaited_once()
        self.assertEqual(self.db.balance(1), 2550)
        self.assertEqual(self.client.create_dm.await_args.args[0].id, 40)
        self.assertIn("approved", self.dm.send.await_args.kwargs["embed"].description)
        await action.callback(self.interaction(30))
        await prompt.sent.callback(self.interaction(40))
        self.assertEqual(len(self.db.history(1, 40)), 1)
        self.assertEqual(self.db.requests(1), [])

        await bot.cashout.callback(self.interaction(30), "25.5", member(40))
        self.assertIn("Paid $25.50", self.dm.send.await_args.kwargs["embed"].description)
        self.assertNotIn("Bank ", self.dm.send.await_args.kwargs["embed"].description)
        await bot.end.callback(self.interaction(30))
        i = self.interaction(40)
        await bot.pnl.callback(i)
        i.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
        self.assertTrue(i.followup.send.await_args.kwargs["file"].fp.read().startswith(b"\x89PNG"))
        i = self.interaction(20)
        await bot.audit.callback(i, 1)
        self.assertIn(b"approved by 30", i.response.send_message.await_args.kwargs["file"].fp.read())

    async def test_banker_can_play_and_confirm(self):
        n = self.open()
        i = self.interaction(30)
        await bot.buyin.callback(i, "20")
        self.assertEqual(self.db.balance(n), 0)
        confirm = self.view(i).children[0]
        self.assertEqual(confirm.item.label, "Confirm my stake")
        await confirm.callback(self.interaction(20))
        self.assertEqual(self.db.balance(n), 0)
        await confirm.callback(self.interaction(30))
        self.assertEqual(self.db.balance(n), 2000)
        self.assertIn("self-confirmed", self.db.audit(1, n, 30))
        self.dm.send.assert_not_awaited()

    async def test_blocked_dm_fallback_and_reject(self):
        n = self.open()
        self.client.create_dm.side_effect = OSError("offline")
        i = self.interaction(40)
        await bot.buyin.callback(i, "20")
        sent = self.interaction(40)
        await self.view(i).sent.callback(sent)
        self.assertIn("/pending", sent.followup.send.await_args.kwargs["embed"].description)
        i = self.interaction(30)
        await bot.pending.callback(i, 1)
        await self.view(i).children[1].callback(self.interaction(30))
        self.assertEqual(self.db.balance(n), 0)
        self.assertEqual(self.db.requests(n), [])
        i = self.interaction(40)
        await bot.session_status.callback(i)
        self.assertIn("rejected", self.message(i))

    async def test_stale_prompt_and_approval_after_handover(self):
        n = self.open()
        player = self.interaction(40)
        await bot.buyin.callback(player, "20")
        banker = self.interaction(30)
        await bot.buyin.callback(banker, "15", member(41))
        old = self.view(banker).children[0]
        await bot.handover.callback(self.interaction(20), member(31))
        await bot.accept.callback(self.interaction(31))
        await old.callback(self.interaction(30))
        await self.view(player).sent.callback(self.interaction(40))
        self.assertEqual(len(self.db.requests(n)), 1)
        self.assertEqual(self.db.balance(n), 0)
        i = self.interaction(31)
        await bot.pending.callback(i)
        self.assertIn("Originally payable to <@30>", self.message(i))

    async def test_dm_membership_check_and_cross_server(self):
        n = self.open()
        i = self.interaction(30)
        await bot.buyin.callback(i, "15", member(41))
        action = self.view(i).children[0]
        await action.callback(self.interaction(30, guild=2))
        self.server.fetch_member.side_effect = OSError()
        dm = self.interaction(30, guild=None)
        await action.callback(dm)
        self.assertIn("/pending", dm.followup.send.await_args.kwargs["embed"].description)
        self.assertEqual(self.db.balance(n), 0)

    async def test_authorization_and_privacy(self):
        for uid, banker in [(40, member(30)), (20, member(30, is_bot=True))]:
            i = self.interaction(uid)
            await bot.start.callback(i, banker)
            self.assertTrue(i.response.send_message.await_args.kwargs["ephemeral"])
        n = self.open()
        self.db.submit(1, n, 41, 41, "123.99")
        for cmd, args in [
            (bot.buyin, ("10", member(42))),
            (bot.pending, ()),
            (bot.cashout, ("0", member(41))),
            (bot.pnl, (member(41),)),
            (bot.history, (member(41),)),
            (bot.audit, ()),
            (bot.cancel, (1,)),
            (bot.end, ()),
            (bot.handover, (member(40),)),
        ]:
            i = self.interaction(40)
            await cmd.callback(i, *args)
            self.assertTrue(i.response.send_message.await_args.kwargs["ephemeral"])
            self.assertNotIn("123.99", self.message(i))
            self.assertNotIn("view", i.response.send_message.await_args.kwargs)
        i = self.interaction(40, channel=999)
        await bot.buyin.callback(i, "15")
        self.assertIn("<#111>", self.message(i))
        for uid in (40, 30, 20):
            i = self.interaction(uid)
            await bot.session_status.callback(i)
            self.assertEqual("123.99" in self.message(i), uid in (30, 20))
        self.assertEqual(len(self.db.requests(n)), 1)
        await bot.cancel.callback(self.interaction(41), 1)
        self.assertEqual(self.db.requests(n), [])

    async def test_departed_player_and_voided_status(self):
        n = self.open()
        r = self.db.submit(1, n, 40, 40, "5")
        _, entry = self.db.decide(1, n, 30, r.id, "approved")
        for args in [{}, {"player_id": "41"}, {"player_id": "40", "player": member(41)}]:
            await bot.cashout.callback(self.interaction(30), "5", **args)
            self.assertEqual(self.db.balance(n), 500)
        await bot.undo.callback(self.interaction(30), entry, player_id="40")
        player = self.interaction(40)
        await bot.session_status.callback(player)
        self.assertIn("voided", self.message(player))
        self.assertEqual(self.db.balance(n), 0)
        r = self.db.submit(1, n, 40, 40, "10")
        self.db.decide(1, n, 30, r.id, "approved")
        await bot.cashout.callback(self.interaction(30), "10", player_id="40")
        self.assertEqual(self.db.balance(n), 0)
        self.db.end(1, n, 30)

    async def test_private_help_before_session(self):
        command = bot.tree.get_command("how").get_command("to").get_command("use")
        self.assertEqual(command.qualified_name, "how to use")
        i = self.interaction(40)
        await command.callback(i)
        self.assertTrue(i.response.send_message.await_args.kwargs["ephemeral"])
        self.assertLessEqual(len(self.message(i)), 2000)
        for name in ("/session start", "/buyin", "/pending", "/cashout", "/pnl"):
            self.assertIn(name, self.message(i))

    async def test_table_buttons_and_forms(self):
        def clicker(uid):
            i = self.interaction(uid)
            i.type = discord.InteractionType.component
            return i

        def button(view, name):
            return next(b for b in view.children if b.item.label == name)

        manager = self.interaction(20)
        await bot.start.callback(manager, member(30))
        accept = button(self.view(manager), "Accept bank")
        await accept.callback(clicker(40))
        self.assertFalse(self.db.session(1).accepted)
        banker = clicker(30)
        await accept.callback(banker)
        panel = banker.response.edit_message.await_args.kwargs["view"]
        self.assertTrue(panel.is_persistent())
        self.assertEqual(len(panel.to_components()), 2)
        buy = button(panel, "Buy in / Rebuy")
        player = clicker(40)
        await buy.callback(player)
        form = player.response.send_modal.await_args.args[0]
        form.amount._value = "25"
        submit = self.interaction(40)
        await form.on_submit(submit)
        sent = clicker(40)
        await self.view(submit).sent.callback(sent)
        cancel = sent.response.edit_message.await_args.kwargs["view"]
        await cancel.children[0].callback(clicker(40))
        self.assertEqual(self.db.requests(1), [])
        payout = button(panel, "Cash out")
        denied = clicker(40)
        await payout.callback(denied)
        denied.response.send_modal.assert_not_awaited()
        cashier = clicker(30)
        await payout.callback(cashier)
        self.assertTrue(cashier.response.send_modal.await_args.args[0].player.required)
        await button(panel, "End session").callback(clicker(30))
        self.open()
        stale = clicker(40)
        await buy.callback(stale)
        stale.response.send_modal.assert_not_awaited()
        self.assertIn("changed", self.message(stale))

    def test_command_schema(self):
        for cmd in bot.tree.get_commands():
            schema = cmd.to_dict(bot.tree)
            self.assertFalse(schema["dm_permission"])
        start = bot.sessions.get_command("start")
        self.assertTrue(start.get_parameter("banker").required)
        self.assertFalse(bot.buyin.get_parameter("player").required)

    def test_png(self):
        for results in [[0], [-999, 505]]:
            self.assertTrue(bot.chart(results).read().startswith(b"\x89PNG"))


if __name__ == "__main__":
    unittest.main()
