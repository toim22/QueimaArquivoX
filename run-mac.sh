#!/bin/bash
cd "$(dirname "$0")"
caffeinate -i runtime/venv/bin/python x_cleaner.py run
