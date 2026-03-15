#!/bin/bash
export CUDA_VISIBLE_DEVICES=""
cd "$(dirname "$0")"
python core_server.py
