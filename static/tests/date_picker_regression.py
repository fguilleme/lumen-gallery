"""Compatibility entry point for the LUMEN calendar acceptance check.

The native date input was replaced by a custom calendar so available media days
can be bold and a separate OK button can commit an explicit draft. This command
now runs the current calendar and progressive rendering regression rather than
requiring the removed native input.

    uv run --no-project --with playwright python static/tests/date_picker_regression.py
"""
import asyncio
from calendar_async_regression import main

if __name__ == '__main__':
    asyncio.run(main())
