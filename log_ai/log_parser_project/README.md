Log Parser Project
This Python project provides a log parser for logs that use the "||" delimiter between fields.

Project structure:
- log_ai/
  - __init__.py
  - log_parser.py  (core parsing module)
  - cli.py          (tiny command-line interface to run the parser)
- pyproject.toml      (build configuration)
- README.md            (this file)

How to use:
- Import and iterate the parser:
  from log_ai.log_parser import parse_logs
  for rec in parse_logs("/path/to/logs"):
      print(rec)

- Or run the CLI script from this repository (no external dependencies required beyond Python):
  python log_parser_project/log_ai/cli.py /path/to/logs

Notes:
- The parser extracts: status (field 13), tid (field 11), timestamp, service, class_name, interaction, error_reason, trigger_code_analysis, and original_line. It yields one dict per log line.
- It uses generator-based processing to handle large log files with minimal memory usage.
