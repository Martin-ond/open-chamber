"""Execute the CI-only shell with fake tools/APT; never install or download."""
import os
from pathlib import Path
import shutil
import subprocess
import pytest
import yaml

SCRIPT='scripts/ensure-ci-document-tools.sh'


def run_setup(tmp_path,missing='',argument='',**flags):
    local=Path('C:/Program Files/Git/bin/bash.exe')
    bash=str(local) if local.exists() else shutil.which('bash')
    if not bash:pytest.skip('Bash required for CI installer regression')
    def posix(path):
        return '/'+path.drive[0].lower()+path.as_posix()[2:] if path.drive else str(path)
    log=tmp_path/'calls';state=tmp_path/'installed'
    log.write_text('',encoding='utf8')
    fake=r'''
record() { printf '%s\n' "$*" >> "$CI_TEST_LOG"; }
available() {
  if [ -f "$CI_TEST_STATE" ]; then [ "${STILL_BAD:-}" != "$1" ];
  else [ "$MISSING" != all ] && [ "$MISSING" != "$1" ]; fi
}
pdftotext() { record "TOOL pdftotext $*"; available pdftotext; }
pdftoppm() { record "TOOL pdftoppm $*"; available pdftoppm; }
antiword() { record "TOOL antiword $*"; available antiword; }
tesseract() {
  record "TOOL tesseract $*"
  available tesseract || return 1
  if [ "$1" = --list-langs ]; then echo eng; if available ces; then echo ces; fi; fi
}
test() {
  if [ "$#" = 2 ] && [ "$1" = -r ]; then
    case "$2" in
      /usr/share/antiword/UTF-8.txt) available mapping; return ;;
      /usr/share/keyrings/ubuntu-archive-keyring.gpg) [ "${BAD_KEY:-0}" = 0 ]; return ;;
    esac
  fi
  builtin test "$@"
}
source() { ID="${FAKE_ID:-ubuntu}"; VERSION_CODENAME="${FAKE_CODENAME:-resolute}"; }
sudo() { record "SUDO $*"; [ "$1" = -n ] || return 99; shift; "$@"; }
apt-get() {
  record "APT $*"
  for arg in "$@"; do
    case "$arg" in Dir::Etc::sourcelist=*) cat "${arg#*=}" >> "$CI_TEST_LOG" ;; esac
  done
  case " $* " in
    *' update '*)
      if [ "${APT_FAIL:-}" = update ]; then return 100; fi
      if [ "${EXHAUST:-0}" = 1 ]; then SECONDS=271; fi ;;
    *' install '*)
      if [ "${APT_FAIL:-}" = install ]; then return 100; fi
      touch "$CI_TEST_STATE" ;;
  esac
}
timeout() { record "TIMEOUT $*"; shift; "$@"; }
export -f record available pdftotext pdftoppm antiword tesseract test source sudo apt-get timeout
'''
    env={**os.environ,'MISSING':missing,'CI_TEST_LOG':posix(log),'CI_TEST_STATE':posix(state),
         'RUNNER_TEMP':posix(tmp_path),'DOCUMENT_TOOLS_INSTALL_TIMEOUT_SECONDS':'300',**flags}
    result=subprocess.run([bash,'--noprofile','--norc','-eo','pipefail','-c',fake+'\nbash '+SCRIPT+' '+argument],
                          env=env,capture_output=True,text=True,encoding='utf8',timeout=15)
    return result,log.read_text(encoding='utf8') if log.exists() else ''


def test_usable_preinstalled_tools_skip_all_apt_and_verify_again(tmp_path):
    r,log=run_setup(tmp_path)
    assert r.returncode==0,r.stderr
    assert 'APT ' not in log and 'SUDO ' not in log
    for tool in ('pdftotext -v','pdftoppm -v','antiword -h','tesseract --version','tesseract --list-langs'):
        assert 'TOOL '+tool in log
    assert run_setup(tmp_path,argument='--verify-only')[0].returncode==0


@pytest.mark.parametrize('missing,packages',[
    ('pdftotext',['poppler-utils']),('pdftoppm',['poppler-utils']),
    ('antiword',['antiword']),('mapping',['antiword']),
    ('ces',['tesseract-ocr-ces']),('tesseract',['tesseract-ocr','tesseract-ocr-ces']),
    ('all',['poppler-utils','antiword','tesseract-ocr','tesseract-ocr-ces'])])
def test_only_unusable_capabilities_are_installed_and_verified(tmp_path,missing,packages):
    r,log=run_setup(tmp_path,missing)
    assert r.returncode==0,r.stderr
    installs=[line for line in log.splitlines() if line.startswith('APT ') and ' install ' in line]
    assert len(installs)==1 and installs[0].split('--reinstall ',1)[1].split()==packages
    assert len([line for line in log.splitlines() if line.startswith('APT ') and line.endswith(' update')])==1
    assert 'URIs: https://archive.ubuntu.com/ubuntu' in log
    assert 'URIs: https://security.ubuntu.com/ubuntu' in log
    assert 'Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg' in log
    assert 'Acquire::Retries=0' in log and 'APT::Update::Error-Mode=any' in log
    assert 'Trusted: yes' not in log and '--allow-unauthenticated' not in log
    assert not list(tmp_path.glob('ci-document-tools.*'))
    _,again=run_setup(tmp_path,missing,argument='--verify-only')
    assert 'APT ' not in again


def test_verification_never_installs_missing_czech_language(tmp_path):
    r,log=run_setup(tmp_path,'ces',argument='--verify-only')
    assert r.returncode==1 and 'APT ' not in log


@pytest.mark.parametrize('phase',['update','install'])
def test_apt_failure_is_not_retried_or_disguised(tmp_path,phase):
    r,log=run_setup(tmp_path,'ces',APT_FAIL=phase)
    assert r.returncode==100
    assert len([line for line in log.splitlines() if line.startswith('APT ') and (' '+phase+' ') in line+' '])==1


def test_failed_functional_postcheck_stops(tmp_path):
    r,_=run_setup(tmp_path,'ces',STILL_BAD='ces')
    assert r.returncode==1 and 'failed verification' in r.stderr


def test_common_install_deadline_preserves_final_verification_reserve(tmp_path):
    r,log=run_setup(tmp_path,'ces',EXHAUST='1')
    assert r.returncode==124 and 'time reserve exhausted' in r.stderr
    assert ' install ' not in log


def test_missing_archive_key_is_never_bypassed(tmp_path):
    r,log=run_setup(tmp_path,'ces',BAD_KEY='1')
    assert r.returncode==2 and 'APT ' not in log


@pytest.mark.parametrize('codename',['noble','resolute'])
def test_supported_current_runner_suites_keep_ubuntu_signature_validation(tmp_path,codename):
    r,log=run_setup(tmp_path,'ces',FAKE_CODENAME=codename)
    assert r.returncode==0 and 'Suites: '+codename+' '+codename+'-updates' in log
    assert 'Suites: '+codename+'-security' in log


def test_bad_image_or_budget_fails_before_apt(tmp_path):
    for flags in ({'FAKE_ID':'other'},{'FAKE_CODENAME':'untrusted;source'},
                  {'DOCUMENT_TOOLS_INSTALL_TIMEOUT_SECONDS':'9999'}):
        r,log=run_setup(tmp_path,'ces',**flags)
        assert r.returncode==2 and 'APT ' not in log


def test_ci_workflow_keeps_fixed_budgets_and_real_ocr_checks():
    workflow=yaml.safe_load(Path('.github/workflows/test.yml').read_text(encoding='utf8'))
    job=workflow['jobs']['test'];assert job['runs-on']=='ubuntu-latest' and job['timeout-minutes']==20
    step=next(s for s in job['steps'] if s.get('name')=='Ubuntu document converters and OCR smoke')
    assert step['timeout-minutes']==7 and step['env']['DOCUMENT_TOOLS_INSTALL_TIMEOUT_SECONDS']=='300'
    assert "timeout 300s bash -ec 'bash "+SCRIPT+"'" in step['run']
    assert 'timeout 30s bash '+SCRIPT+' --verify-only' in step['run']
    assert 'apt-get update' not in step['run']
    for command in ('pdftotext -v','pdftoppm -v','antiword -h','tesseract --version','tesseract --list-langs'):
        assert 'timeout 10s '+command in step['run']
    assert 'grep -qx ces' in step['run'] and 'test -r /usr/share/antiword/UTF-8.txt' in step['run']
    assert any(s.get('run')=='pytest -q' for s in job['steps'])
    assert 300+30+5*10<step['timeout-minutes']*60<job['timeout-minutes']*60
