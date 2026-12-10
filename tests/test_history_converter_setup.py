"""Run the actual workflow shell without apt, sudo, downloads or production I/O."""
import os
from pathlib import Path
import shutil
import subprocess

import pytest
import yaml


def run_setup(tmp_path,history,installed,download_exit=0,broken='',daily=''):
    workflow=Path('.github/workflows/foundation.yml').read_text(encoding='utf8')
    steps=yaml.safe_load(workflow)['jobs']['foundation']['steps']
    blocks=[step for step in steps if step.get('name')=='Local document converters']
    assert len(blocks)==1 and isinstance(blocks[0].get('run'),str)
    shell=blocks[0]['run']
    bash=shutil.which('bash') or 'C:/Program Files/Git/bin/bash.exe'
    if not Path(bash).exists():pytest.skip('Bash required')
    fake=r'''
python() { [ "$1" = -c ] && [[ "$2" == *"import docx,pypdf"* ]] || return 98; echo NATIVE_READERS; }
command() { if [ "$1" = -v ] && [ "$2" = antiword ]; then [ "$INSTALLED" = 1 ] || { [ -n "${converter_dir:-}" ] && [ -x "$converter_dir/usr/bin/antiword" ]; }; else builtin command "$@"; fi; }
sudo() { echo "SUDO $*"; }
bash() { [ "$*" = 'scripts/ensure-document-tools.sh' ] || return 99; echo "REGULAR_HELPER $*"; }
timeout() { echo "TIMEOUT $1"; shift; "$@"; }
apt-get() { echo "APT $*"; [ "$DOWNLOAD_EXIT" = 0 ] || return "$DOWNLOAD_EXIT"; touch antiword_fake.deb; }
dpkg-deb() {
  if [ "$1" = -f ]; then
    if [ "$BROKEN" = package ]; then echo other; else echo antiword; fi
  else
    echo "EXTRACT $1"
    mkdir -p "$3/usr/bin" "$3/usr/share/antiword"
    if [ "$BROKEN" != binary ]; then printf '#!/bin/sh\nexit 0\n' > "$3/usr/bin/antiword"; chmod +x "$3/usr/bin/antiword"; fi
    if [ "$BROKEN" != mapping ]; then touch "$3/usr/share/antiword/UTF-8.txt"; fi
  fi
}
'''
    env={**os.environ,'HISTORY_OPERATION':history,'DAILY_PN_IDS':daily,'INSTALLED':str(installed),
         'DOWNLOAD_EXIT':str(download_exit),'BROKEN':broken,'RUNNER_TEMP':str(tmp_path),
         'GITHUB_PATH':str(tmp_path/'github-path'),'GITHUB_ENV':str(tmp_path/'github-env')}
    return subprocess.run([bash,'--noprofile','--norc','-eo','pipefail','-c',fake+shell],
                          env=env,capture_output=True,text=True,encoding='utf-8',timeout=10)


def test_historical_preinstalled_converter_needs_no_apt(tmp_path):
    r=run_setup(tmp_path,'active-historical-completion-20261023',1)
    assert r.returncode==0,r.stderr
    assert r.stdout==''


def test_historical_rootless_download_skips_index_refresh_and_install_hooks(tmp_path):
    r=run_setup(tmp_path,'active-historical-completion-20261023',0)
    assert r.returncode==0,r.stderr
    assert r.stdout.splitlines()==['TIMEOUT 20s','APT -o Acquire::Retries=0 -o Acquire::http::Timeout=10 download antiword','EXTRACT --extract']
    assert '/usr/bin' in (tmp_path/'github-path').read_text()
    assert 'ANTIWORDHOME=' in (tmp_path/'github-env').read_text()
    assert '/usr/share/antiword' in (tmp_path/'github-env').read_text()


@pytest.mark.parametrize('fault',['package','binary','mapping'])
def test_invalid_converter_fails_before_environment_publication(tmp_path,fault):
    r=run_setup(tmp_path,'active-historical-completion-20261023',0,broken=fault)
    assert r.returncode!=0
    assert not (tmp_path/'github-path').exists()
    assert not (tmp_path/'github-env').exists()


@pytest.mark.parametrize('failure',[42,124])
def test_failed_or_timed_out_download_never_runs_extractor_or_processing(tmp_path,failure):
    r=run_setup(tmp_path,'active-historical-completion-20261023',0,download_exit=failure)
    assert r.returncode==failure
    assert 'EXTRACT' not in r.stdout and 'SUDO' not in r.stdout
    assert not (tmp_path/'github-env').exists()


def test_regular_foundation_delegates_to_shared_converter_helper(tmp_path):
    r=run_setup(tmp_path,'',1)
    assert r.returncode==0,r.stderr
    # The actual helper is exercised separately; this workflow test must not
    # invoke an unmocked child shell, sudo or APT on the developer's machine.
    assert r.stdout.splitlines()==['REGULAR_HELPER scripts/ensure-document-tools.sh']


def test_daily_native_branch_does_not_run_apt_or_legacy_setup(tmp_path):
    r=run_setup(tmp_path,'',0,daily='["psp:10:sd:2337"]')
    assert r.returncode==0 and r.stdout.splitlines()==['NATIVE_READERS']
    assert not(tmp_path/'github-env').exists()


def test_daily_native_branch_rejects_historical_combination(tmp_path):
    r=run_setup(tmp_path,'historical',0,daily='["psp:10:sd:2337"]')
    assert r.returncode!=0 and 'APT'not in r.stdout and 'NATIVE_READERS'not in r.stdout
