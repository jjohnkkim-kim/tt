from datetime import date

from hbr.config import get_settings
from hbr.reports.daily import build_for_user, render_html, render_text
from hbr.reports.mailer import recipient_addresses, send_daily_reports
from tests.conftest import TODAY


def test_report_has_all_sections_and_top10(demo_repo):
    data = build_for_user(demo_repo, None, TODAY, briefing=False)
    html = render_html(data, "http://app")
    for h in ["1. 신규 입찰 현황", "2. 마감 임박 입찰", "3. 계약 만료 예정", "4. 경쟁사 신규 수주",
              "5. Opportunity TOP 10", "6. AI 추천 Action", "7. 병원별 주요 이슈"]:
        assert h in html
    assert len(data["top"]) == 10 and data["actions"] and "http://app" in html
    assert "Daily Report" in render_text(data)


def test_report_escapes_html(demo_repo):
    demo_repo.upsert("bids", [{"bid_key": "xss", "bid_ntce_no": "xss", "title": "<script>alert(1)</script> 의약품",
                               "hospital_id": 1, "inst_name": "x", "bid_date": TODAY.isoformat(), "budget": 1e8,
                               "deadline": "2026-10-12T10:00:00+09:00", "is_pharma": True, "product_tags": []}])
    html = render_html(build_for_user(demo_repo, None, TODAY, briefing=False))
    assert "<script>alert(1)" not in html and "&lt;script&gt;" in html


def test_bid_rows_link_to_notice(demo_repo):
    row = {"hospital_id": 1, "inst_name": "x", "bid_date": TODAY.isoformat(), "budget": 9e9,
           "deadline": "2026-10-12T10:00:00+09:00", "is_pharma": True, "product_tags": []}
    demo_repo.upsert("bids", [{**row, "bid_key": "lnk", "bid_ntce_no": "lnk", "title": "링크있는 의약품",
                               "url": "https://www.g2b.go.kr/link?no=lnk"},
                              {**row, "bid_key": "bad", "bid_ntce_no": "bad", "title": "링크없는 의약품",
                               "url": "javascript:alert(1)"}])
    html = render_html(build_for_user(demo_repo, None, TODAY, briefing=False))
    assert 'href="https://www.g2b.go.kr/link?no=lnk"' in html and ">링크있는 의약품</a>" in html
    assert "javascript:alert" not in html and "링크없는 의약품" in html   # http(s) 가 아니면 링크 없이 글자만


def test_monday_lookback_covers_weekend():
    from hbr.reports.daily import _lookback

    assert _lookback(date(2026, 10, 5)) == 3 and _lookback(date(2026, 10, 8)) == 1   # 월요일 / 목요일


def test_watched_hospitals_marked(demo_repo):
    u = demo_repo.ensure_user("s@x.com", "영업", "sales")
    demo_repo.add_watch(u["id"], 1)
    html = render_html(build_for_user(demo_repo, u, TODAY, briefing=False))
    assert "★" in html and "영업님을 위한" in html


def test_send_daily_reports_is_idempotent(demo_repo, tmp_path):
    u = demo_repo.ensure_user("s@x.com", "영업", "sales")
    demo_repo.update("users", {"personal_email": "me@gmail.com"}, [("id", "eq", u["id"])])
    s = get_settings()
    assert recipient_addresses(demo_repo.get_user("s@x.com")) == ["s@x.com", "me@gmail.com"]
    first = send_daily_reports(demo_repo, s, TODAY, briefing=False)
    assert first == {"sent": 2, "failed": 0, "skipped": 0}
    again = send_daily_reports(demo_repo, s, TODAY, briefing=False)
    assert again == {"sent": 0, "failed": 0, "skipped": 2}
    rows = demo_repo.rows("email_reports")
    assert {r["status"] for r in rows} == {"dry_run"} and "Daily Report" in rows[0]["subject"]


def test_disabled_users_get_no_report(demo_repo):
    u = demo_repo.ensure_user("s@x.com", "영업", "sales")
    demo_repo.update("users", {"report_enabled": False}, [("id", "eq", u["id"])])
    assert send_daily_reports(demo_repo, get_settings(), TODAY, briefing=False)["sent"] == 0
    assert not [r for r in demo_repo.rows("email_reports") if r["recipient"] == "s@x.com"]


def test_failed_send_is_recorded_and_retried(demo_repo, monkeypatch):
    import hbr.reports.mailer as m

    demo_repo.ensure_user("s@x.com", "영업", "sales")
    monkeypatch.setattr(m, "send_email", lambda *a, **k: (_ for _ in ()).throw(m.MailError("smtp down")))
    st = send_daily_reports(demo_repo, get_settings(), TODAY, briefing=False)
    assert st["failed"] >= 1 and demo_repo.rows("email_reports")[0]["status"] == "failed"
    monkeypatch.setattr(m, "send_email", lambda *a, **k: "sent")
    st = send_daily_reports(demo_repo, get_settings(), TODAY, briefing=False)
    assert st["sent"] >= 1 and demo_repo.rows("email_reports")[0]["status"] == "sent"


def test_instant_alert_dispatch(demo_repo):
    from hbr.alerts_dispatch import dispatch
    from hbr.analytics.alerts import generate_alerts

    u = demo_repo.ensure_user("s@x.com", "영업", "sales")
    demo_repo.insert("subscriptions", [{"user_id": u["id"], "hospital_id": None, "alert_types": None}])
    generate_alerts(demo_repo, TODAY)
    res = dispatch(demo_repo, get_settings())
    assert res["alerts"] > 0 and res["emails"] == 1 and res["failed"] == 0
    assert dispatch(demo_repo, get_settings())["alerts"] == 0        # 발송 완료 처리


def test_report_builds_in_bids_only_state(repo):
    """낙찰·계약 수집 전(입찰공고만 모드)에도 리포트가 만들어져야 한다."""
    repo.upsert("hospitals", [{"name": "테스트병원", "name_norm": "테스트병원", "hospital_type": "병원", "is_active": True}])
    hid = repo.hospital_id_by_name("테스트병원")
    repo.upsert("bids", [{"bid_key": "b1", "bid_ntce_no": "b1", "bid_ntce_ord": "000", "title": "[의약품] 구매",
                          "hospital_id": hid, "inst_name": "테스트병원", "bid_date": TODAY.isoformat(), "budget": 1e8,
                          "deadline": "2026-10-12T10:00:00+09:00", "is_pharma": True, "product_tags": ["의약품(일반)"]}])
    data = build_for_user(repo, {"id": -1, "name": "t"}, TODAY, briefing=False)
    assert data["summary"]["new_bids"] == 1 and data["summary"]["competitor_awards"] == 0 and data["summary"]["expiring"] == 0
    assert "Daily Report" in render_text(data) and "테스트병원" in render_html(data)


def test_bid_times_from_raw_and_estimated_deadline(demo_repo):
    from hbr.analytics.data import load_snapshot, when_text
    from hbr.etl.normalize import normalize_bid

    base = {"bidNtceOrd": "000", "bidNtceNm": "의약품 구매", "dmndInsttNm": "서울대학교병원", "bidNtceDate": "2026-10-08",
            "opengDate": "2026-10-19", "opengTm": "11:00"}
    full = normalize_bid({**base, "bidNtceNo": "T1", "bidClseDate": "2026-10-19", "bidClseTm": "10:00"})
    assert full["deadline"] == "2026-10-19T10:00:00+09:00"            # 마감 시각까지 저장
    none = normalize_bid({**base, "bidNtceNo": "T2", "bidClseDate": "", "bidClseTm": ""})
    assert none["deadline"] is None                                    # 전자입찰이 아닌 공고: API 가 종료일시를 주지 않는다
    demo_repo.upsert("bids", [{**full, "hospital_id": 1}, {**none, "hospital_id": 1}])
    b = load_snapshot(demo_repo).bids.set_index("bid_ntce_no")
    assert when_text(b.loc["T1"]) == "등록 10/08 · 마감 10/19 10:00 · 개찰 10/19 11:00"
    assert when_text(b.loc["T2"], "closing") == "마감 10/19 11:00(추정) · 개찰 10/19 11:00"
    assert bool(b.loc["T2", "deadline_estimated"]) and not bool(b.loc["T1", "deadline_estimated"])


def test_local_addresses_are_not_recipients():
    """dev@local · *.local 은 메일 서버가 없는 개발용 주소 — 반송되므로 수신자에서 뺀다."""
    assert recipient_addresses({"email": "dev@local", "personal_email": "me@gmail.com"}) == ["me@gmail.com"]
    assert recipient_addresses({"email": "Dev@Local", "personal_email": "qa@staging.local"}) == []
    assert recipient_addresses({"email": " a@b.com ", "personal_email": None}) == ["a@b.com"]
    assert recipient_addresses({"email": "a@b.com", "personal_email": "A@B.com"}) == ["a@b.com"]


def test_send_daily_reports_skips_local_addresses(repo, monkeypatch):
    import hbr.reports.mailer as m

    sent: list[str] = []
    monkeypatch.setattr(m, "send_email", lambda settings, to, subject, html, text="": sent.append(to) or "sent")
    dev = repo.ensure_user("dev@local", "개발", "admin")
    repo.update("users", {"personal_email": "qa@staging.local"}, [("id", "eq", dev["id"])])
    repo.ensure_user("s@x.com", "영업", "sales")
    stats = send_daily_reports(repo, get_settings(), TODAY, briefing=False)
    assert sent == ["s@x.com"]                                   # 개발용 주소로는 발송 시도 자체를 하지 않는다
    assert stats == {"sent": 1, "failed": 0, "skipped": 0}
    assert not [r for r in repo.rows("email_reports") if r["recipient"].endswith("local")]


def test_alert_dispatch_skips_local_addresses(demo_repo, monkeypatch):
    import hbr.alerts_dispatch as d
    from hbr.analytics.alerts import generate_alerts

    sent: list[str] = []
    monkeypatch.setattr(d, "send_email", lambda settings, to, subject, html, text="": sent.append(to) or "sent")
    dev = demo_repo.ensure_user("dev@local", "개발", "admin")
    demo_repo.update("users", {"personal_email": "qa@staging.local"}, [("id", "eq", dev["id"])])
    demo_repo.insert("subscriptions", [{"user_id": dev["id"], "hospital_id": None, "alert_types": None}])
    real = demo_repo.ensure_user("s@x.com", "영업", "sales")
    demo_repo.insert("subscriptions", [{"user_id": real["id"], "hospital_id": None, "alert_types": None}])
    generate_alerts(demo_repo, TODAY)
    res = d.dispatch(demo_repo, get_settings())
    assert res["alerts"] > 0 and res["failed"] == 0
    assert sent == ["s@x.com"] and res["emails"] == 1                # 같은 알림을 받는 실제 주소 1개만 발송


def test_closing_section_sorted_by_deadline(demo_repo):
    rows = build_for_user(demo_repo, None, TODAY, briefing=False)["closing"]
    ddays = [r["dday"] for r in rows if not r["watched"]]
    assert ddays == sorted(ddays)                                      # 마감 임박은 빨리 끝나는 공고가 위에
