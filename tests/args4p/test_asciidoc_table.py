from unittest import TestCase

import smart_tests.args4p as args4p


class AsciidocTableGenerationTest(TestCase):
    """Test suite for format_asciidoc_table()"""

    def test_pipe_in_metavar_is_escaped(self):
        """A metavar containing '|' must not break the AsciiDoc table by opening a new cell"""
        @args4p.command("snapshot-tool")
        @args4p.option("--input-snapshot-id", "input_snapshot_id", metavar="ID|@FILE", help="Snapshot identifier")
        def snapshot_cmd(input_snapshot_id: str = ""):
            """A command with a pipe in its option metavar."""
            pass

        table = snapshot_cmd.format_asciidoc_table(program_name='hello')

        self.assertIn("ID\\|@FILE", table)
        self.assertNotIn("ID|@FILE", table)

    def test_pipe_in_help_text_is_escaped(self):
        """A help string containing '|' must also be escaped"""
        @args4p.command("level-tool")
        @args4p.option("--level", "level", metavar="low|medium|high", help="Severity level: low|medium|high")
        def level_cmd(level: str = "low"):
            """A command with pipes in both its metavar and help text."""
            pass

        table = level_cmd.format_asciidoc_table(program_name='hello')

        self.assertIn("low\\|medium\\|high", table)
        self.assertNotIn("low|medium|high", table)

    def test_pipe_in_argument_is_escaped(self):
        """Argument metavar and help text containing '|' must be escaped too"""
        @args4p.command("arg-tool")
        @args4p.argument("mode", metavar="MODE", help="Mode: a|b|c")
        def arg_cmd(mode: str = ""):
            """A command with a pipe in its argument help text."""
            pass

        table = arg_cmd.format_asciidoc_table(program_name='hello')

        self.assertIn("Mode: a\\|b\\|c", table)
        self.assertNotIn("Mode: a|b|c", table)

    def test_table_without_pipes_is_unaffected(self):
        """Values without '|' should render unchanged"""
        @args4p.command("plain-tool")
        @args4p.option("--name", "name", metavar="NAME", help="A plain option")
        def plain_cmd(name: str = ""):
            """A plain command without any pipes."""
            pass

        table = plain_cmd.format_asciidoc_table(program_name='hello')

        self.assertIn("`--name` NAME", table)
        self.assertIn("A plain option", table)
