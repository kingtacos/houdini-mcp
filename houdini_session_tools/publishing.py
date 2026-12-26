"""GitHub publishing in the MCP process, never on Houdini's UI thread."""
import base64
import hashlib
import json
import os
import re
import ssl
import sys
from pathlib import Path
from urllib.parse import quote
from urllib.request import Request, urlopen

DEFAULT_REPOSITORY = os.environ.get('HOUDINI_SESSION_PUBLISH_REPO', '')


def credentials(root=None, preferences=None):
    token = os.environ.get('HOUDINI_GITHUB_TOKEN')
    root = Path(root) if root else Path(__file__).resolve().parents[1]
    for name in ('publish.json', 'update.json'):
        file = root / '.runtime' / name
        if not token and file.exists():
            token = json.loads(file.read_text())['token']
    if not token and preferences:
        file = Path(preferences) / 'houdini_effects_library/credentials.json'
        if file.exists():
            token = json.loads(file.read_text())['token']
    if not token:
        raise ValueError('Set HOUDINI_GITHUB_TOKEN or .runtime/publish.json on the publishing machine. '
                         'Publishing can reuse the updater credential if it has repository write access.')
    return token


class GitHub:
    def __init__(self, repository, token=None):
        repository = repository or DEFAULT_REPOSITORY
        if not repository or not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repository):
            raise ValueError('Pass repository="owner/repository" or set HOUDINI_SESSION_PUBLISH_REPO')
        self.repository = repository
        self.token = token or credentials()

    def request(self, path, method='GET', body=None):
        context = ssl.create_default_context()
        if sys.platform == 'darwin' and Path('/etc/ssl/cert.pem').exists():
            context.load_verify_locations(cafile='/etc/ssl/cert.pem')
        request = Request('https://api.github.com/repos/' + self.repository + path,
                          data=json.dumps(body).encode() if body is not None else None,
                          method=method, headers={'Authorization': 'Bearer ' + self.token,
                              'Accept': 'application/vnd.github+json', 'Content-Type': 'application/json',
                              'X-GitHub-Api-Version': '2022-11-28', 'User-Agent': 'Houdini-Session-Tools'})
        with urlopen(request, timeout=30, context=context) as response:
            return json.load(response)

    def head(self, branch):
        return self.request('/git/ref/heads/' + quote(branch, safe=''))['object']['sha']

    def target(self, branch):
        head = self.head(branch)
        data = self.request('/contents/manifest.json?ref=' + head)
        manifest = json.loads(base64.b64decode(data['content']))
        if manifest.get('schema') != 1 or not isinstance(manifest.get('tools'), list):
            raise ValueError('Repository needs an Effects Library schema 1 manifest')
        return {'repository': self.repository, 'branch': branch, 'head': head, 'manifest': manifest}




def publish_package(package, github, message):
    """One commit contains builder + baseline + manifest; never force-push."""
    target, entry = package['target'], package['entry']
    branch, head = target['branch'], target['head']
    if github.repository != target['repository'] or github.head(branch) != head:
        raise ValueError('GitHub main changed since preparation; review latest main and prepare again')
    expected_paths = ({row['path'] for row in entry['files']} | {'manifest.json'}
                      if entry.get('kind') == 'hda' else {entry['path'], entry['snapshot'], 'manifest.json'})
    if set(package['files']) != expected_paths:
        raise ValueError('Unexpected files in rig publication')
    data = {name: base64.b64decode(content, validate=True) for name, content in package['files'].items()}
    if hashlib.sha256(data[entry['path']]).hexdigest() != entry['sha256']:
        raise ValueError('Builder digest mismatch')
    if entry.get('kind') == 'hda':
        if len({row['path'] for row in entry['files']}) != len(entry['files']):
            raise ValueError('Duplicate asset publication paths')
        prefix = entry['path'].removesuffix('asset.json')
        if not prefix.startswith('assets/') or not prefix.endswith('/') or '..' in prefix.split('/'):
            raise ValueError('Invalid asset publication root')
        for row in entry['files']:
            if not row['path'].startswith(prefix) or '..' in row['path'].split('/'):
                raise ValueError('Asset publication escaped its directory')
            if hashlib.sha256(data[row['path']]).hexdigest() != row['sha256']:
                raise ValueError('Asset file digest mismatch')
        library = json.loads(data[entry['path']])
        for relative, checksum in dict(library.get('source_files', {}), **library['files']).items():
            if prefix + relative not in data or hashlib.sha256(data[prefix + relative]).hexdigest() != checksum:
                raise ValueError('Asset manifest references an unverified file')
    parent = github.request('/git/commits/' + head)
    tree = []
    for name, content in package['files'].items():
        blob = github.request('/git/blobs', 'POST', {'content': content, 'encoding': 'base64'})
        tree.append({'path': name, 'mode': '100644', 'type': 'blob', 'sha': blob['sha']})
    new_tree = github.request('/git/trees', 'POST', {'base_tree': parent['tree']['sha'], 'tree': tree})
    commit = github.request('/git/commits', 'POST',
                            {'message': message, 'tree': new_tree['sha'], 'parents': [head]})
    # A concurrent commit after the first check also prevents a non-fast-forward update.
    github.request('/git/refs/heads/' + quote(branch, safe=''), 'PATCH', {'sha': commit['sha'], 'force': False})
    return {'published': True, 'commit': commit['sha'], 'version': entry['version'],
            'repository': target['repository'], 'branch': branch,
            'url': 'https://github.com/' + target['repository'] + '/commit/' + commit['sha']}




def write_status(file, value):
    temporary = file.with_suffix('.new')
    temporary.write_text(json.dumps(value))
    temporary.replace(file)






