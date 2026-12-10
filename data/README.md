# Review data

`official-sample.json` is a linked example derived from existing official PSP and Senate regression inputs. It contains cases, procedural events and links, a sample of official publication references, PN register observations, and references to final plenary votes and a Senate programme. It is not a production database export.

The checked-in regression fixtures hold source-attributed official extracts and synthetic scenarios. `tests/fixtures/content-completeness/sources.json` records provenance for invitation inputs. `tests/fixtures/pn-independent-relevance.json` contains public legislative source examples for thematic analysis. The demo UI uses synthetic data separately.

The retained source extracts and legislative document fixtures come from official parliamentary publications. Invitations and programme attachments with uncertain redistribution rights have been replaced with purpose-built offline fixtures. [Fixture provenance](fixture-provenance.json) distinguishes those replacements from the linked originals. HTML extracts omit page scripts, tracking and stylesheet assets. Separate sources and third-party dependencies retain their own terms.

Czech Copyright Act No. 121/2000 Coll., section 3(a), addresses the public-interest exclusion for official works, including parliamentary publications. The status of independently authored attachments, images and presentations requires separate assessment. The Chamber's data page describes the supplied datasets and formats. It does not state a blanket licence for all linked attachments. [Official statute](https://e-sbirka.gov.cz/sb/2000/121?odkazId=31793635) · [Parliamentary data portal](https://www.psp.cz/sqw/hp.sqw?k=1300)
