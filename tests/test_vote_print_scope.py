from foundation_events import transcript_votes

CASE={'id':'psp:10:print:116','period':10,'print_no':'116'}
URL='https://www.psp.cz/eknih/2025ps/stenprot/014schuz/bqbs/b23101201.htm'
RESULT='<p><a href="/sqw/hlasy.sqw?g=87221">Hlasování číslo 117</a> pro 142 proti 0 návrh byl přijat.</p>'

def parse(body):
    return transcript_votes('<div id="main-content">'+body+'</div>',CASE,URL,'2026-09-27T00:00:00Z')

def test_mentions_do_not_establish_a_proceeding():
    for text in ['V debatě připomínám sněmovní tisk 116.',
                 'Sněmovní tisk 116 a sněmovní tisk 145 byly zmíněny v debatě.']:
        assert parse('<p>'+text+'</p>'+RESULT)[0]['metadata']['case_link']['state']=='unverified'

def test_explicit_unique_vote_subject_is_verified():
    assert parse('<p>Hlasujeme o tisku 116.</p>'+RESULT)[0]['metadata']['case_link']['state']=='verified'

def test_formal_agenda_and_live_result_preserve_verified_link():
    assert parse('<p align="center">Sněmovní tisk 116 – třetí čtení</p>'+RESULT)[0]['metadata']['case_link']['state']=='verified'

def test_other_procedural_heading_clears_print_context():
    assert parse('<p align="center">Sněmovní tisk 116</p><p align="center">Harmonogram státního závěrečného účtu</p>'+RESULT)[0]['metadata']['case_link']['state']=='unverified'

def test_multiple_explicit_targets_are_not_unique():
    assert parse('<p>Hlasujeme o tisku 116 a 145.</p>'+RESULT)[0]['metadata']['case_link']['state']=='unverified'

def test_real_87221_retrospective_reference_is_not_a_vote_result():
    body='<p align="center">Sněmovní tisk 116</p><p>Poslankyně Olga Richterová: Bylo to 3. prosince 2019, tehdy to bylo <a href="/sqw/hlasy.sqw?G=87221">117. hlasování</a>.</p>'
    assert parse(body)==[]

def test_retrospective_result_numbers_cannot_create_links():
    assert parse('<p align="center">Sněmovní tisk 116</p>'+RESULT.replace('pro 142','Tehdy pro 142'))[0]['metadata']['case_link']['state']=='unverified'

def test_later_personal_recording_correction_cannot_downgrade_verified_vote():
    body='<p align="center">Sněmovní tisk 116</p>'+RESULT
    body+='<p>Pouze pro stenozáznam: při <a href="/sqw/hlasy.sqw?g=87221">hlasování 117</a> jsem hlasoval proti. Nezpochybňuji hlasování.</p>'
    rows=parse(body)
    assert len(rows)==1 and rows[0]['metadata']['case_link']['state']=='verified'
