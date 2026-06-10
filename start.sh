#!/bin/bash
# AcademiQ v3 — Start Script (Mac / Linux)
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR"
G='\033[0;32m'; Y='\033[1;33m'; R='\033[0;31m'; B='\033[1m'; N='\033[0m'
echo ""; echo -e "${B}  AcademiQ v3 — Research Job Portal${N}"; echo ""
command -v python3 &>/dev/null || { echo -e "${R}Python 3 not found.${N}"; exit 1; }
echo -e "${G}✔ $(python3 --version)${N}"
[ ! -d "venv" ] && python3 -m venv venv
venv/bin/pip install -q --upgrade pip
venv/bin/pip install -q flask flask-cors
mkdir -p data
echo -e "${G}✔ Starting at http://localhost:${1:-5000}${N}"
echo -e "  Default admin: nishant.kk@outlook.in / ${Y}admin123${N}"
echo -e "  Press Ctrl+C to stop."
echo ""
export PORT="${1:-5000}"
cd backend && ../venv/bin/python app.py
