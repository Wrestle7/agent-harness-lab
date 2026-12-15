from click import HelpFormatter


def test_paragraph():
    text = "Use --export-log-format for internationalization today"
    formatter = HelpFormatter(width=13)
    formatter.write_text(text)
    assert formatter.getvalue().split() == text.split()


def test_usage():
    args = "--load-local-config FILE OUTPUT"
    formatter = HelpFormatter(width=17)
    formatter.write_usage("app", args)
    assert formatter.getvalue().split()[-3:] == args.split()


def test_options():
    desc = "Set --application-cache-directory manually before initialization"
    formatter = HelpFormatter(width=20)
    formatter.write_dl([("-d", desc)])
    assert formatter.getvalue().split() == ["-d", *desc.split()]
