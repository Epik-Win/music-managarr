"""Discord refuses every slash command when one description is too long
(HTTP 400, error 50035), so all of them stay within its limits."""
import discord_bot


def test_every_slash_command_and_option_description_fits_discords_limit():
    for command in discord_bot.bot.tree.get_commands():
        assert 1 <= len(command.description) <= 100, command.name
        for parameter in getattr(command, 'parameters', []):
            assert len(parameter.description or '') <= 100, (command.name, parameter.name)
