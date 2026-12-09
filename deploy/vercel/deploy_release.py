"""Deploy the tested image profile without rebuilding model weights.

The normal vercel.json stays source-based for future code changes and Git builds.
"""
from pathlib import Path
import argparse
import subprocess

parser = argparse.ArgumentParser()
parser.add_argument('--project', required=True)
parser.add_argument('--scope', required=True)
parser.add_argument('--prod', action='store_true')
parser.add_argument('--skip-domain', action='store_true')
args = parser.parse_args()
root = Path(__file__).resolve().parents[2]
config = root / 'vercel.json'
original = config.read_bytes()
release = (Path(__file__).parent / 'release-services.json').read_bytes()
try:
    config.write_bytes(release)
    command = [
        'npm', 'exec', '--yes', '--package=vercel@68.9.0', '--', 'vercel', 'deploy',
        '--project', args.project, '--scope', args.scope, '--yes', '--no-wait',
    ]
    if args.prod:
        command.append('--prod')
    if args.skip_domain:
        command.append('--skip-domain')
    result = subprocess.run(command, cwd=root)
finally:
    if config.read_bytes() == release:
        config.write_bytes(original)
    else:
        raise RuntimeError('vercel.json foi alterado durante o deploy; alterações externas foram preservadas.')
raise SystemExit(result.returncode)
