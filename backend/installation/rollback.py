"""Offline, reproducible rollback bundle. Its ONLY launcher forces blocked mode.

No imports of the application/server until manifest verification during launch.
Building/verifying copies public code/assets only; never configuration or state.
"""
import hashlib
import json
from pathlib import Path
import shutil
from installation import require

SCHEMA='mon-disp-01-rollback-blocked-v1'
SOURCE_ROOT=Path(__file__).resolve().parents[2]
ENTRY='''import argparse
from pathlib import Path
import sys
sys.dont_write_bytecode=True
root=Path(__file__).resolve().parent
sys.path.insert(0,str(root/'backend'))
from installation.rollback import launch
p=argparse.ArgumentParser(description='Verified rollback with network admissions blocked')
p.add_argument('--config',required=True)
p.add_argument('--manifest-sha256',required=True)
a=p.parse_args()
raise SystemExit(launch(root,a.config,a.manifest_sha256))
'''


def digest(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def build(output,frontend):
    output,frontend=Path(output),Path(frontend)
    require(output.resolve()!=SOURCE_ROOT and SOURCE_ROOT not in output.resolve().parents,'ROLLBACK_OUTSIDE_SOURCE')
    require(output.is_absolute() and not output.exists() and not output.is_symlink(),'ROLLBACK_NEW_ABSOLUTE_PATH')
    require(frontend.is_dir() and (frontend/'index.html').is_file(),'ROLLBACK_FRONTEND_REQUIRED')
    output.mkdir(mode=0o700)
    files=[]
    for directory in ('app','installation','migrations','security_migrations'):
        for source in sorted((SOURCE_ROOT/'backend'/directory).rglob('*.py')):
            require(not source.is_symlink(),'ROLLBACK_NO_SYMLINKS')
            files.append((source,source.relative_to(SOURCE_ROOT)))
    for source in sorted(frontend.rglob('*')):
        require(not source.is_symlink(),'ROLLBACK_NO_SYMLINKS')
        if source.is_file():
            require(source.suffix in {'.html','.js','.css','.svg','.png','.ico','.woff','.woff2'},'ROLLBACK_ASSET_TYPE')
            files.append((source,Path('frontend')/source.relative_to(frontend)))
    for source,relative in files:
        target=output/relative;target.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
        shutil.copyfile(source,target);target.chmod(0o600)
    (output/'rollback_entry.py').write_text(ENTRY);(output/'rollback_entry.py').chmod(0o600)
    hashes={p.relative_to(output).as_posix():digest(p) for p in sorted(output.rglob('*')) if p.is_file()}
    manifest=dict(schema=SCHEMA,network_mode='blocked',monitoring_started=False,
                  database_writes_on_boot=False,files=hashes)
    path=output/'manifest.json';path.write_text(json.dumps(manifest,sort_keys=True,indent=2)+'\n');path.chmod(0o600)
    verify(output,digest(path))
    return dict(directory=str(output),manifest_sha256=digest(path),files=len(hashes))


def verify(root,expected_sha256):
    root=Path(root);path=root/'manifest.json'
    require(root.is_dir() and not root.is_symlink() and not path.is_symlink() and digest(path)==expected_sha256,'ROLLBACK_MANIFEST_MISMATCH')
    manifest=json.loads(path.read_text())
    require(manifest['schema']==SCHEMA and manifest['network_mode']=='blocked' and manifest['monitoring_started'] is False and manifest['database_writes_on_boot'] is False,'ROLLBACK_POLICY')
    require(not any(p.is_symlink() for p in root.rglob('*')),'ROLLBACK_NO_SYMLINKS')
    actual={p.relative_to(root).as_posix() for p in root.rglob('*') if p.is_file()}-{'manifest.json'}
    require(actual==set(manifest['files']),'ROLLBACK_FILE_SET')
    for name,expected in manifest['files'].items():
        relative=Path(name)
        require(not relative.is_absolute() and '..' not in relative.parts,'ROLLBACK_UNSAFE_PATH')
        p=root/relative
        require(not any(part.is_symlink() for part in (p,*p.parents)) and digest(p)==expected,'ROLLBACK_FILE_MISMATCH')
    require((root/'rollback_entry.py').read_text()==ENTRY,'ROLLBACK_ENTRY_POLICY')
    return manifest


def application(config,frontend=None):
    from installation.runtime import create_standard_app
    return create_standard_app(config,rollback=True,frontend_dist=frontend)


def launch(root,config,manifest_sha256):
    try:
        verify(root,manifest_sha256)
        from installation.config import Settings
        from installation.https import run_dev_https
        from app.dedicated import _secret
        settings=Settings.load(config)
        require(settings.values['environment']=='DEV','ROLLBACK_DEV_ONLY')
        from ipaddress import ip_address
        address=ip_address(settings.values['https']['bind'])
        require(address.is_loopback and str(address)=='127.0.0.1','ROLLBACK_LOOPBACK_ONLY')
        _secret(settings.values['https']['key'])
        run_dev_https(str(address),settings.values['https']['port'],lambda:application(config,Path(root)/'frontend'),
                      settings.values['https']['certificate'],settings.values['https']['key'])
        return 0
    except BaseException:
        # Fixed code only: no raw errors/configuration/credentials on stderr.
        print('ROLLBACK_REFUSED_OR_UNCERTAIN')
        return 78
