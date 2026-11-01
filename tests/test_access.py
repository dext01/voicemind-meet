"""First-run, remote boundaries and portable handouts."""
import dataclasses
import importlib.util
import sys
import time
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from meetbot import server, config, launch
from meetbot.handout import to_html
from meetbot.meeting import Meeting
from test_product import client, login


def meeting():
    return {'title':'План <script>alert(1)</script>', 'started_at':1760000000, 'duration':120,
            'participants':[{'name':'Анна'}], 'url':'https://private.example/r?jwt=secret-jwt',
            'notes':{'summary':'Согласовали <img src=https://evil.test/x>', 'review_status':'draft',
                     'action_items':[{'task':'Смета', 'owner':'Анна', 'due':'завтра', 'quote':'готовлю смету'}]},
            'transcript':[{'speaker':'Анна','start':0,'text':'PRIVATE TRANSCRIPT'}], 'incomplete':True}


def test_handout_no_active_content_or_hidden_transcript():
    html=to_html(meeting())
    assert 'PRIVATE TRANSCRIPT' not in html and 'secret-jwt' not in html
    assert '<script>' not in html and '<img' not in html
    assert '&lt;script&gt;' in html and "default-src 'none'" in html
    assert 'Черновик' in html and 'Запись неполная' in html and 'готовлю смету' in html
    assert 'PRIVATE TRANSCRIPT' in to_html(meeting(),transcript=True)


def test_html_endpoint_keeps_auth_and_viewer_scope(client):
    c,_=client
    m=Meeting('handout','','','',asr=None,notes=None,browsers=None);m.full=meeting
    server.S.meetings[m.id]=m
    assert c.get('/api/meetings/handout/export.html').status_code==401
    login(c,'viewer-test')
    result=c.get('/api/meetings/handout/export.html')
    assert result.status_code==200 and 'attachment' in result.headers['content-disposition']
    assert 'PRIVATE TRANSCRIPT' not in result.text
    assert 'PRIVATE TRANSCRIPT' in c.get('/api/meetings/handout/export.html?transcript=true').text
    assert c.post('/api/admin/launch-ticket').status_code==403


def test_owner_ticket_one_use_local_only_and_expiring(client,monkeypatch):
    c,_=client;launch._tickets.clear()
    with TestClient(server.app,base_url='http://127.0.0.1',client=('127.0.0.1',5010)) as local:
        assert local.post('/api/admin/launch-ticket').status_code==401
        login(local)
        token=local.post('/api/admin/launch-ticket').json()['token']
        assert token not in str(launch._tickets)
        local.cookies.clear()
        assert local.post('/api/local-session',json={'token':token},headers={'Origin':'https://evil.test'}).status_code==403
        assert local.post('/api/local-session',json={'token':token},headers={'X-Forwarded-For':'100.64.0.1'}).status_code==403
        assert local.post('/api/local-session',json={'token':token},headers={'Host':'mac.tail.ts.net'}).status_code==403
        assert local.post('/api/local-session',json={'token':token}).status_code==200
        assert local.get('/api/session').json()['role']=='editor'
        assert local.post('/api/local-session',json={'token':token}).status_code==401
        token=local.post('/api/admin/launch-ticket').json()['token']
        now=time.monotonic();monkeypatch.setattr(launch.time,'monotonic',lambda:now+61)
        assert local.post('/api/local-session',json={'token':token}).status_code==401
    login(c)
    assert c.post('/api/admin/launch-ticket').status_code==403


def test_deep_link_login_preserves_only_local_routes(client):
    c,_=client
    r=c.get('/m/example',headers={'Accept':'text/html'},follow_redirects=False)
    assert r.headers['location']=='/login?next=%2Fm%2Fexample'
    login(c)
    for path in ('/help','/access'):assert c.get(path).status_code==200


def test_availability_counts_background_notes(client,monkeypatch):
    c,cfg=client;login(c)
    limit=dataclasses.replace(cfg,max_meetings=1)
    monkeypatch.setattr(server,'settings',limit)
    monkeypatch.setattr(config,'settings',limit)
    try:
        m=Meeting('active','','Встреча','',asr=None,notes=None,browsers=None);m.status='done';m.notes_status='working'
        server.S.meetings[m.id]=m
        assert c.get('/api/availability').json()['busy'] is True
        assert c.post('/api/import',content=b'not uploaded').status_code==429
        m.notes_status='done'
        assert c.get('/api/availability').json()=={'busy':False,'active':[]}
    finally:server.settings=cfg


@pytest.mark.parametrize('value',['http://team.test','https://u:p@team.test','https://team.test/path','https://team.test?token=x','https://localhost','https://team.test/#a'])
def test_team_url_validation(value):
    with pytest.raises(ValueError):dataclasses.replace(config.settings,public_url=value)


def access_module():
    directory=Path(__file__).resolve().parents[1]/'scripts'
    sys.path.insert(0,str(directory))
    try:
        spec=importlib.util.spec_from_file_location('team_access',directory/'team_access.py')
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module);return module
    finally:sys.path.remove(str(directory))


def test_private_access_refuses_other_routes_and_funnel():
    access=access_module();host='mac.tailabc.ts.net'
    cfg={'TCP':{'443':{'HTTPS':True}},'Web':{host+':443':{'Handlers':{'/':{'Proxy':'http://127.0.0.1:8700'}}}}}
    assert access.owns_config(cfg,host,8700)
    assert not access.owns_config(cfg,host,9999)
    assert not access.owns_config(dict(cfg,AllowFunnel={host+':443':True}),host,8700)
    cfg['Web'][host+':443']['Handlers']['/another']={'Proxy':'http://127.0.0.1:8080'}
    assert not access.owns_config(cfg,host,8700)


def test_team_env_update_preserves_credentials_and_private_permissions(tmp_path,monkeypatch):
    access=access_module();monkeypatch.setattr(access.pilot,'ROOT',tmp_path)
    path=tmp_path/'.env';path.write_text('VM_PASSWORD=keep-secret\nVM_PUBLIC_URL=https://old.ts.net\n# comment\n')
    access.configure_env({'VM_PUBLIC_URL':'https://mac.tailabc.ts.net','VM_TRUSTED_PROXIES':'127.0.0.1,::1'})
    assert 'VM_PASSWORD=keep-secret' in path.read_text() and '# comment' in path.read_text()
    assert path.read_text().count('VM_PUBLIC_URL=')==1
    assert path.stat().st_mode & 0o077 == 0


@pytest.mark.parametrize('value',['null','{}'])
def test_empty_tailscale_serve_config(value,monkeypatch):
    from types import SimpleNamespace
    access=access_module()
    monkeypatch.setattr(access.subprocess,'run',lambda *a,**kw:SimpleNamespace(returncode=0,stdout=value))
    assert access.run_json('tailscale','serve','status','--json')=={}


def test_proxy_https_cookie_csrf_and_untrusted_forwarding(client):
    from meetbot import security
    wrapped=security._Peer(server.app,trusted=('127.0.0.1',))
    headers={'Origin':'https://mac.tailabc.ts.net','X-Forwarded-Proto':'https','X-Forwarded-For':'100.64.0.9'}
    with TestClient(wrapped,base_url='http://mac.tailabc.ts.net',client=('127.0.0.1',3000)) as proxied:
        response=proxied.post('/api/session',json={'password':'editor-test'},headers=headers)
        assert response.status_code==200,response.text
        assert all('Secure' in value for value in response.headers.get_list('set-cookie'))
        assert proxied.post('/api/session',json={'password':'editor-test'},headers=dict(headers,Origin='https://evil.test')).status_code==403
    with TestClient(wrapped,base_url='http://mac.tailabc.ts.net',client=('203.0.113.1',3000)) as remote:
        assert remote.post('/api/session',json={'password':'editor-test'},headers=headers).status_code==403


@pytest.mark.parametrize('endpoint,expected',[
    ('http://127.0.0.1:8179',True),('http://[::1]:8179',True),('http://localhost:8179',True),
    ('https://ai.company.test',False),('http://127.0.0.1.evil.test:8179',False),
    ('https://user:pass@127.0.0.1:8179',False),('file:///models',False)])
def test_desktop_local_inference_is_derived_from_runtime_settings(client,monkeypatch,endpoint,expected):
    c,cfg=client;login(c)
    modified=dataclasses.replace(cfg,llm_url=endpoint)
    monkeypatch.setattr(server,'settings',modified)
    assert c.get('/api/session').json()['local_inference'] is expected
