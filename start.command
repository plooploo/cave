#!/bin/bash
# Double-cliquer ce fichier dans le Finder pour lancer la cave.
cd "$(dirname "$0")"
python3 server.py
