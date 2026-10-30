"""One-shot container initialization; the application remains uid 1000, no capabilities."""
from pathlib import Path
import os


def main():
    key=Path('/run/secrets/backup_key').read_bytes()
    if len(key)!=32:raise ValueError('Backup key must contain exactly 32 bytes')
    for name in ('/data','/backups','/run/voicemind'):
        p=Path(name);p.mkdir(parents=True,exist_ok=True)
        for item in (p,*p.rglob('*')):
            if item.is_symlink(): raise ValueError('Symlinks are not allowed in private service volumes')
            os.chown(item,0,0);item.chmod(0o700 if item.is_dir() else 0o600);os.chown(item,1000,1000)
    target=Path('/run/voicemind/backup.key');temporary=target.with_suffix('.tmp')
    temporary.write_bytes(key);temporary.chmod(0o600);os.chown(temporary,1000,1000);temporary.replace(target)

if __name__=='__main__':main()
