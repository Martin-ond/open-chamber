import hashlib
from amendment_interpretation import amendment_summary,amendment_legal_interpretation,LEGAL_VERSION

def test_spaced_justification_summary_is_specific_and_source_bound():
    text='V § 4 se doplňuje odstavec 2.\nO d ů v o d n ě n í\nNavržená úprava zavádí povinnost zveřejnit seznam poskytovatelů v elektronické podobě. Zveřejnění má umožnit kontrolu údajů.'
    result=amendment_summary(text,'https://www.psp.cz/sqw/text/orig2.sqw?idd=1','v')
    assert result['state']=='verified_extract'
    assert 'povinnost zveřejnit seznam poskytovatelů' in result['text']
    assert result['summary_version']=='purpose-extract-3'
    assert all(q in text for q in result['quotes'])

def test_new_legal_reading_has_brief_summary_without_rewriting_existing_contracts():
    text='V kapitole 317 se zvyšují výdaje na podporu bydlení o částku 4 000 000 000 Kč.\nO d ů v o d n ě n í\nNavržená úprava zvyšuje podporu bydlení a přesouvá prostředky z jiných kapitol státního rozpočtu.'
    result=amendment_legal_interpretation(text,'https://www.psp.cz/sqw/text/orig2.sqw?idd=1','v','a'*64)
    assert result['version']==LEGAL_VERSION=='pn-legal-evidence-3'
    assert result['summary']['state']=='verified_extract'
    assert 'podporu bydlení' in result['summary']['text']
    assert result['text_sha256']==hashlib.sha256(text.encode()).hexdigest()
    assert result['limitations']['proposal_is_not_enacted_law'] is True

def test_no_specific_change_is_not_replaced_by_an_invented_summary():
    result=amendment_summary('Pozměňovací návrh\nPodpis poslance.','https://www.psp.cz/sqw/text/orig2.sqw?idd=1','v')
    assert result['state']=='unverified'

def test_repeal_of_proposed_points_is_a_concrete_change():
    text='V článku I se body 1 a 2 zrušují. Dosavadní body 3 až 5 se označují jako body 1 až 3.'
    result=amendment_summary(text,'https://www.psp.cz/sqw/text/orig2.sqw?idd=1','v')
    assert result['state']=='verified_extract'
    assert 'body 1 a 2 zrušují' in result['text']
