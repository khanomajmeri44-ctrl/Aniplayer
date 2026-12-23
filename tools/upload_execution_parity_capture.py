"""Capture source-proven old upload execution traces without real external access."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-root", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    source = Path(args.source_root).resolve()
    author = Path(__file__).resolve().parents[1]
    script = "import hashlib,inspect,json,sys,tempfile,threading\nfrom pathlib import Path\nfrom types import SimpleNamespace\nimport ab_bangumi_monitor as core\nfrom upload_execution_parity_scenarios import observations,HASH\nfrom upload_installation_parity_scenarios import ManualCache\nfrom upload_planning_parity_scenarios import encode\nimport io\nsource=Path(sys.argv[1]).resolve()\nassert Path(core.__file__).resolve()==source/'ab_bangumi_monitor.py'\nassert 'torrents = self.qb.torrents()' in inspect.getsource(core.Monitor.upload_for_torrent),'Refuse migrated execution facade'\ndef make(root,opts):\n trace=[];cache=ManualCache()\n settings=SimpleNamespace(downloads_host=root,path_aliases={},upload_max_bytes=100000000)\n class QB:\n  paused=False\n  def torrents(self):\n   trace.append(['torrents'])\n   if opts.get('qb_error'):raise OSError('qB unavailable')\n   if opts.get('missing_qb'):return []\n   return [{'hash':HASH,'name':'Show 01','content_path':opts.get('content_path',str(root/'Show/01.mkv')),'save_path':'/downloads/Show','size':0 if opts.get('metadl') else 10,'state':'pausedDL' if self.paused else ('metaDL' if opts.get('metadl') else 'pausedDL'),'dlspeed':0,'upspeed':0}]\n  def pause(self,value):self.paused=True;trace.append(['pause',value])\n  def resume(self,value):trace.append(['resume',value])\n  def add_torrent_bytes(self,data,name,path):trace.append(['add_torrent',data.hex(),name,path])\n qb=QB()\n def read(url,**kw):\n  trace.append(['rss',url,kw])\n  if opts.get('rss_error'):raise OSError('RSS unavailable')\n  return opts.get('torrent_bytes',encode({b'info':{b'name':b'01.mkv',b'length':10}}))\n def context(payload):\n  trace.append(['source_context',payload])\n  return {'url':'https://fixture.invalid/'+HASH+'.torrent','hash':HASH,'name':'Show 01','source_type':'rss'}, {'save_path':opts.get('save_path','/downloads/Show')}\n m=core.Monitor.__new__(core.Monitor);m.settings=settings;m.qb=qb;m.cache=cache;m.job_lock=threading.RLock()\n m.rss=SimpleNamespace(registered_purpose=lambda url:'mikan',fetch_bytes=read)\n m.source_upload_context=context\n def ensure(values):\n  trace.append(['ensure',values])\n  if opts.get('busy'):raise ValueError('target busy')\n m.ensure_upload_targets_available=ensure\n m.upload_installation=core._upload_installation.UploadInstallationService(cache=cache,root=lambda:root,timestamp=lambda:'2026-10-06T00:00:00+00:00',clock=lambda:1000,token=lambda:'fixed')\n m.upload_finalization=core._upload_finalization.UploadFinalizationService(qb=lambda:qb)\n item={'id':7,'title':'Show','local':{'paths':[str(root/'Show')],'files':[{'kind':'video','completed':True,'episode':1,'relative':'existing.mkv','name':'existing.mkv'}]},'episode_statuses':[{'episode':1,'qb_tasks':[{'hash':HASH}]}]}\n m.status_item_by_id=lambda identifier:None if opts.get('missing_item') else item\n m.ab_bangumi_row=lambda identifier:{'save_path':opts.get('save_path','/downloads/Show')}\n return m,trace,cache\ndef conflict_factory(rows):\n m=core.Monitor.__new__(core.Monitor);m.job_lock=threading.RLock();m._background_jobs_unlocked=lambda:rows\n return lambda hashes:core.Monitor.ensure_upload_targets_available(m,hashes)\nwith tempfile.TemporaryDirectory() as folder:value=observations(Path(folder),make,conflict_factory)\noutput=Path(sys.argv[2]);output.write_text(json.dumps(value,ensure_ascii=False,sort_keys=True,indent=2)+'\\n')\nprint(json.dumps({'observations':len(value),'source_sha256':hashlib.sha256(Path(core.__file__).read_bytes()).hexdigest(),'sha256':hashlib.sha256(output.read_bytes()).hexdigest()}))\n"
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(source), str(source / "backend"), str(author / "tests")])}
    child = subprocess.run(
        [sys.executable, "-c", script, str(source), str(Path(args.output).resolve())],
        cwd=source,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if child.returncode:
        raise SystemExit(child.stderr or child.stdout)
    print(child.stdout.strip())


if __name__ == "__main__":
    main()
