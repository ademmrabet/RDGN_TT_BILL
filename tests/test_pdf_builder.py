from ttbill.parser import is_voice_sms_detail_page
from ttbill.pdf_builder import kept_pages


def test_calls_and_sms_pages_are_classified_as_required_details():
    assert is_voice_sms_detail_page("Communications Nationales")
    assert is_voice_sms_detail_page("Communications Internationales")
    assert is_voice_sms_detail_page("Date Heure N° appelé Durée Prix (HT)")
    assert is_voice_sms_detail_page("SMS sur-taxés")
    assert not is_voice_sms_detail_page("Internet Mobile Date Heure Volume (en Ko)")


def test_trimmed_sections_keep_voice_pages_inside_their_middle_ranges():
    rec = {
        "E": 100,
        "F": 110,
        "U": (102, 105),
        "V": (107, 109),
        "required_detail_pages": (103, 108),
    }
    assert kept_pages(rec) == [100, 101, 103, 106, 108, 110]
