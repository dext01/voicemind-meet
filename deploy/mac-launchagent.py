#!/usr/bin/env python3
"""Generate opt-in launchd service files; install with the documented launchctl commands."""
import plistlib
from pathlib import Path
root=Path(__file__).resolve().parent.parent
out=root/'.runtime';out.mkdir(exist_ok=True,mode=0o700)
common={'WorkingDirectory':str(root),'ProcessType':'Background','ThrottleInterval':30,
        'StandardOutPath':str(out/'launchd.log'),'StandardErrorPath':str(out/'launchd.log')}
for label, command,extra in [
    ('ru.voicemind.meet','serve',{'ProcessType':'Interactive','EnvironmentVariables':{'VM_SERVICE_GROUP':'1'},'RunAtLoad':True,'KeepAlive':{'SuccessfulExit':False}}),
    ('ru.voicemind.meet.backup','backup-auto',{'StartInterval':3600,'RunAtLoad':True}),
]:
    cfg={**common,'Label':label,'ProgramArguments':[str(root/'.venv/bin/python'),str(root/'scripts/pilot.py'),command],**extra}
    path=out/(label+'.plist');path.write_bytes(plistlib.dumps(cfg));path.chmod(0o600)
    print(path)
