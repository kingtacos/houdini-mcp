"""Deploy with Wrangler. Cloudflare credentials are supplied through the environment.
Set CLOUDFLARE_API_TOKEN / CLOUDFLARE_ACCOUNT_ID, then run this externally.
Optional: --secrets /private/path/tokens.json with CONTROLLER_TOKEN and AGENT_TOKEN.
"""
import argparse
import json
import subprocess
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument('--secrets', type=Path)
args = parser.parse_args()
root = Path(__file__).resolve().parents[1]
command = ['node', str(root / 'relay/node_modules/wrangler/bin/wrangler.js')]
config = ['--config', str(root / 'relay/wrangler.jsonc')]
subprocess.run(command + ['deploy'] + config, cwd=root, check=True)
if args.secrets:
    secrets = json.loads(args.secrets.read_text())
    if set(secrets) != {'CONTROLLER_TOKEN', 'AGENT_TOKEN'} or any(len(v) < 32 for v in secrets.values()):
        raise ValueError('Provide separate long controller and agent secrets')
    subprocess.run(command + ['secret', 'bulk'] + config, input=json.dumps(secrets), text=True, cwd=root, check=True)
