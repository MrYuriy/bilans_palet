"""Stock counts (inwentaryzacja), also the starting stock: the count sheet,
the difference, and what stays in the history."""

from datetime import timedelta

import pytest

from app.services.day_close_service import DayCloseService
from tests.conftest import line, login, make_user, move, stock_of, warehouse_today


def counted(carrier_type: str, quantity: int) -> dict:
    return {"carrier_type_uuid": carrier_type, "counted_quantity": quantity}


async def count(client, headers, *lines, **fields):
    return await client.post(
        "/inventories", headers=headers, json={"lines": list(lines), **fields}
    )


async def receive(client, headers, carrier_type: str, quantity: int):
    response = await move(
        client, headers, "OTHER_RECEIPT", line(carrier_type, quantity)
    )
    assert response.status_code == 200, response.text


async def test_a_shortage_is_written_as_a_minus(client, admin_headers, carriers):
    await receive(client, admin_headers, carriers.euro, 100)

    response = await count(
        client, admin_headers, counted(carriers.euro, 96), document_number=" SP/1 "
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["type"], body["type_label"]) == ("INVENTORY", "Inwentaryzacja")
    assert body["operation_date"] == warehouse_today().isoformat()
    assert body["document_number"] == "SP/1"
    assert [(ln["carrier_type"]["name"], ln["quantity"]) for ln in body["lines"]] == [
        ("EURO", -4)
    ]
    assert body["inventory_lines"] == [
        {
            "carrier_type": {"uuid": carriers.euro, "name": "EURO"},
            "system_quantity": 100,
            "counted_quantity": 96,
            "difference": -4,
        }
    ]


async def test_a_surplus_is_written_as_a_plus(client, admin_headers, carriers):
    await receive(client, admin_headers, carriers.euro, 100)

    response = await count(client, admin_headers, counted(carriers.euro, 103))

    assert response.json()["lines"][0]["quantity"] == 3


async def test_a_matching_count_is_kept_without_lines(client, admin_headers, carriers):
    await receive(client, admin_headers, carriers.euro, 100)

    response = await count(client, admin_headers, counted(carriers.euro, 100))

    body = response.json()
    assert body["lines"] == []
    assert [r["difference"] for r in body["inventory_lines"]] == [0]


async def test_the_starting_stock_is_a_first_count(client, admin_headers, carriers):
    response = await count(
        client,
        admin_headers,
        counted(carriers.euro, 1200),
        counted(carriers.damaged, 40),
        counted(carriers.single, 300),
        comment="Stan początkowy",
    )

    assert response.status_code == 200, response.text
    current = await stock_of(
        client, admin_headers, carriers.euro, carriers.damaged, carriers.single
    )
    assert (current["EURO"], current["EURO uszkodzone"], current["Jednorazowe"]) == (
        1200,
        40,
        300,
    )


async def test_a_count_brings_a_negative_stock_back(client, admin_headers, carriers):
    await move(client, admin_headers, "ECOM_TRANSFER", line(carriers.euro, 30))

    response = await count(client, admin_headers, counted(carriers.euro, 10))

    assert response.json()["lines"][0]["quantity"] == 40
    assert (await stock_of(client, admin_headers))["EURO"] == 10


async def test_only_counted_rows_change(client, admin_headers, carriers):
    await receive(client, admin_headers, carriers.euro, 100)
    await receive(client, admin_headers, carriers.single, 50)

    await count(client, admin_headers, counted(carriers.euro, 90))

    current = await stock_of(client, admin_headers)
    assert (current["EURO"], current["Jednorazowe"]) == (90, 50)


@pytest.mark.parametrize(
    ("lines", "message"),
    [
        ([], "Dodaj co najmniej jedną pozycję"),
        ([("euro", -1)], "Policzona ilość nie może być ujemna"),
        ([("euro", 1), ("euro", 2)], "Pozycja EURO występuje dwa razy"),
        ([("inactive", 1)], "Typ nośnika „CHEP” jest nieaktywny"),
    ],
)
async def test_invalid_counts(client, admin_headers, carriers, lines, message):
    response = await count(
        client,
        admin_headers,
        *(counted(getattr(carriers, t), q) for t, q in lines),
    )

    assert response.status_code == 400
    assert response.json() == {"message": message}


async def test_the_sheet_lists_every_active_type(client, admin_headers, carriers):
    await receive(client, admin_headers, carriers.euro, 70)

    response = await client.get("/inventories/sheet", headers=admin_headers)

    assert response.status_code == 200, response.text
    assert [
        (r["group"]["name"], r["carrier_type"]["name"], r["system_quantity"])
        for r in response.json()
    ] == [
        ("EUR", "EURO", 70),
        ("EUR", "EURO uszkodzone", 0),
        ("EUR", "EURO utylizacja", 0),
        ("Jednorazowe", "Jednorazowe", 0),
    ]


async def test_a_viewer_cannot_count(client, session, carriers):
    await make_user(session, "jan", role="viewer")
    headers = await login(client, "jan")

    sheet = await client.get("/inventories/sheet", headers=headers)
    approve = await count(client, headers, counted(carriers.euro, 1))

    assert sheet.status_code == approve.status_code == 403


async def test_counts_are_in_the_movement_history(client, admin_headers, carriers):
    await count(client, admin_headers, counted(carriers.euro, 5))

    listed = await client.get("/movements?type=INVENTORY", headers=admin_headers)

    assert [m["type_label"] for m in listed.json()] == ["Inwentaryzacja"]
    assert listed.json()[0]["inventory_lines"][0]["counted_quantity"] == 5


# ---------- a count entered later ("na dzień") ----------

TODAY = warehouse_today()
COUNT_DAY = TODAY - timedelta(days=1)


async def counted_yesterday(client, session, headers, carriers):
    """100 EURO by the end of yesterday (closed), then 30 more today, as an
    import booked after the count would."""
    response = await move(
        client, headers, "OTHER_RECEIPT", line(carriers.euro, 100), day=COUNT_DAY
    )
    assert response.status_code == 200, response.text
    await DayCloseService(session).close_due_days()
    await receive(client, headers, carriers.euro, 30)


async def test_a_count_entered_later_keeps_what_was_booked_since(
    client, session, admin_headers, carriers
):
    await counted_yesterday(client, session, admin_headers, carriers)

    response = await count(
        client,
        admin_headers,
        counted(carriers.euro, 90),
        counted_on=COUNT_DAY.isoformat(),
    )

    assert response.status_code == 200, response.text
    body = response.json()
    # Booked on the day it was counted on, not today.
    assert (body["operation_date"], body["counted_on"]) == (
        COUNT_DAY.isoformat(),
        COUNT_DAY.isoformat(),
    )
    assert body["inventory_lines"][0]["system_quantity"] == 100
    assert body["lines"][0]["quantity"] == -10
    # Counted 90 yesterday, 30 came in since.
    assert (await stock_of(client, admin_headers))["EURO"] == 120


async def daily_euro(client, headers, day):
    balance = (
        await client.get(
            "/balances/daily", headers=headers, params={"day": day.isoformat()}
        )
    ).json()
    [euro] = [
        r
        for g in balance["groups"]
        for r in g["rows"]
        if r["carrier_type"]["name"] == "EURO"
    ]
    return euro


async def test_the_closed_day_is_balanced_again(
    client, session, admin_headers, carriers
):
    await counted_yesterday(client, session, admin_headers, carriers)

    await count(
        client,
        admin_headers,
        counted(carriers.euro, 90),
        counted_on=COUNT_DAY.isoformat(),
    )
    euro = await daily_euro(client, admin_headers, COUNT_DAY)

    assert (euro["corrections"], euro["closing"]) == (-10, 90)


async def test_the_closed_days_after_it_are_balanced_again(
    client, session, admin_headers, carriers
):
    two_days_ago = TODAY - timedelta(days=2)
    await move(
        client,
        admin_headers,
        "OTHER_RECEIPT",
        line(carriers.euro, 100),
        day=two_days_ago,
    )
    await move(
        client, admin_headers, "OTHER_RECEIPT", line(carriers.euro, 20), day=COUNT_DAY
    )
    await DayCloseService(session).close_due_days()

    response = await count(
        client,
        admin_headers,
        counted(carriers.euro, 90),
        counted_on=two_days_ago.isoformat(),
    )

    assert response.status_code == 200, response.text
    assert (await daily_euro(client, admin_headers, two_days_ago))["closing"] == 90
    yesterday = await daily_euro(client, admin_headers, COUNT_DAY)
    assert (yesterday["opening"], yesterday["closing"]) == (90, 110)
    assert (await stock_of(client, admin_headers))["EURO"] == 110


async def test_the_sheet_of_an_earlier_day(client, session, admin_headers, carriers):
    await counted_yesterday(client, session, admin_headers, carriers)

    rows = (
        await client.get(
            "/inventories/sheet",
            headers=admin_headers,
            params={"counted_on": COUNT_DAY.isoformat()},
        )
    ).json()

    assert rows[0]["system_quantity"] == 100


async def test_a_count_of_today_is_an_ordinary_count(client, admin_headers, carriers):
    await receive(client, admin_headers, carriers.euro, 100)

    response = await count(
        client, admin_headers, counted(carriers.euro, 96), counted_on=TODAY.isoformat()
    )

    assert response.json()["counted_on"] is None
    assert response.json()["lines"][0]["quantity"] == -4


@pytest.mark.parametrize(
    ("day", "message"),
    [
        (TODAY + timedelta(days=1), "Data spisu nie może być z przyszłości"),
        (TODAY - timedelta(days=32), "Spis można wprowadzić najwyżej 31 dni wstecz"),
        (COUNT_DAY, f"Doba {COUNT_DAY:%d.%m.%Y} nie jest jeszcze zamknięta"),
    ],
)
async def test_invalid_count_days(client, admin_headers, carriers, day, message):
    response = await count(
        client, admin_headers, counted(carriers.euro, 1), counted_on=day.isoformat()
    )

    assert response.status_code == 400
    assert response.json() == {"message": message}


async def test_a_later_count_is_not_undone(client, session, admin_headers, carriers):
    await counted_yesterday(client, session, admin_headers, carriers)
    await count(client, admin_headers, counted(carriers.euro, 125))

    undoing = await count(
        client,
        admin_headers,
        counted(carriers.euro, 90),
        counted_on=COUNT_DAY.isoformat(),
    )
    other_type = await count(
        client,
        admin_headers,
        counted(carriers.single, 5),
        counted_on=COUNT_DAY.isoformat(),
    )

    assert undoing.status_code == 400
    assert undoing.json() == {
        "message": f"Typ EURO ma już spis z {TODAY:%d.%m.%Y}"
        f" — spis z {COUNT_DAY:%d.%m.%Y} by go cofnął"
    }
    assert other_type.status_code == 200, other_type.text
