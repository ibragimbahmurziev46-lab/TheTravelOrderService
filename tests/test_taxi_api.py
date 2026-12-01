"""11 сквозных тестов по чек-листу ТЗ — по одному тесту на пункт.

Запуск (из папки Task4):  venv\\Scripts\\python.exe -m pytest -v
"""
import json
import time

from sqlalchemy import func, select

from app.database import SessionLocal
from app.models import Offer, OfferStatus, Order, OrderStatus, User

PASSWORD = "secret123"
ORDER = {"from_point": "Аэропорт", "to_point": "Центр", "price": 500}


# --- Вспомогательные функции: чтобы сами тесты читались как шаги сценария -----


def register(client, username, role):
    """Регистрация пользователя с ролью passenger/driver."""
    return client.post(
        "/auth/register",
        json={"username": username, "password": PASSWORD, "role": role},
    )


def login(client, username, password=PASSWORD):
    """Вход по логину и паролю."""
    return client.post("/auth/login", json={"username": username, "password": password})


def auth(token):
    """Заголовок Authorization с JWT."""
    return {"Authorization": f"Bearer {token}"}


def get_token(client, username, role):
    """Регистрирует пользователя и возвращает его JWT."""
    assert register(client, username, role).status_code == 201
    response = login(client, username)
    assert response.status_code == 200, response.text
    return response.json()["access_token"]


def create_order(client, token, **fields):
    """Создаёт заказ от имени пассажира и возвращает его JSON."""
    response = client.post("/orders", json={**ORDER, **fields}, headers=auth(token))
    assert response.status_code == 201, response.text
    return response.json()


def create_offer(client, token, order_id, price=450, eta_minutes=5):
    """Отправляет отклик на заказ от имени водителя."""
    return client.post(
        f"/orders/{order_id}/offers",
        json={"price": price, "eta_minutes": eta_minutes},
        headers=auth(token),
    )


def read_sse_events(stream, names, timeout=10):
    """Читает поток SSE, пока не получит по одному событию каждого имени."""
    events = {}
    current = None
    deadline = time.monotonic() + timeout
    for line in stream.iter_lines():
        if line.startswith("event: "):
            current = line[len("event: "):]
        elif line.startswith("data: ") and current in names and current not in events:
            events[current] = json.loads(line[len("data: "):])
        if all(name in events for name in names):
            return events
        if time.monotonic() > deadline:
            break
    raise AssertionError(f"Не дождались SSE-событий {names}. Пришло: {events}")


# --- 1. Регистрация пассажира и водителя -------------------------------------


def test_01_register_passenger_and_driver(client):
    """Регистрация пассажира и водителя."""
    passenger = register(client, "ivan_passenger", "passenger")
    driver = register(client, "petr_driver", "driver")

    assert passenger.status_code == 201
    assert driver.status_code == 201
    assert passenger.json()["role"] == "passenger"
    assert driver.json()["role"] == "driver"

    # Оба пользователя реально сохранены в БД.
    with SessionLocal() as db:
        usernames = set(db.scalars(select(User.username)).all())
    assert usernames == {"ivan_passenger", "petr_driver"}


# --- 2. Вход с правильным и неправильным паролем -----------------------------


def test_02_login_valid_and_invalid_password(client):
    """Верный пароль — JWT, неверный пароль — 401."""
    register(client, "ivan_passenger", "passenger")

    good = login(client, "ivan_passenger", PASSWORD)
    assert good.status_code == 200
    assert good.json()["token_type"] == "bearer"
    assert good.json()["access_token"].count(".") == 2  # header.payload.signature

    bad = login(client, "ivan_passenger", "wrong-password")
    assert bad.status_code == 401
    assert "access_token" not in bad.json()


# --- 3. Создание заказа пассажиром -------------------------------------------


def test_03_create_order_by_passenger(client):
    """Пассажир создаёт заказ, заказ сохраняется в БД."""
    passenger_token = get_token(client, "ivan_passenger", "passenger")

    response = client.post("/orders", json=ORDER, headers=auth(passenger_token))

    assert response.status_code == 201
    order = response.json()
    assert order["status"] == "open"
    assert order["price"] == ORDER["price"]

    with SessionLocal() as db:
        saved = db.get(Order, order["id"])
        assert saved is not None
        assert saved.status == OrderStatus.open
        assert saved.from_point == ORDER["from_point"]
        assert saved.to_point == ORDER["to_point"]
        assert saved.price == ORDER["price"]


# --- 4. Создание заказа от имени водителя ------------------------------------


def test_04_create_order_by_driver_forbidden(client):
    """Водитель не может создать заказ — 403 и в БД ничего не появляется."""
    driver_token = get_token(client, "petr_driver", "driver")

    response = client.post("/orders", json=ORDER, headers=auth(driver_token))

    assert response.status_code == 403
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Order)) == 0


# --- 5. Отправка отклика водителем -------------------------------------------


def test_05_create_offer_by_driver(client):
    """Водитель откликается на заказ, отклик сохраняется в БД."""
    passenger_token = get_token(client, "ivan_passenger", "passenger")
    driver_token = get_token(client, "petr_driver", "driver")
    order = create_order(client, passenger_token)

    response = create_offer(client, driver_token, order["id"], price=450, eta_minutes=5)

    assert response.status_code == 201
    offer = response.json()
    assert offer["order_id"] == order["id"]
    assert offer["driver_name"] == "petr_driver"
    assert offer["status"] == "pending"

    with SessionLocal() as db:
        saved = db.get(Offer, offer["id"])
        assert saved is not None
        assert saved.order_id == order["id"]
        assert saved.price == 450
        assert saved.eta_minutes == 5
        assert saved.status == OfferStatus.pending


# --- 6. Повторный отклик того же водителя ------------------------------------


def test_06_duplicate_offer_by_same_driver(client):
    """Второй отклик того же водителя на тот же заказ запрещён (409)."""
    passenger_token = get_token(client, "ivan_passenger", "passenger")
    driver_token = get_token(client, "petr_driver", "driver")
    order = create_order(client, passenger_token)

    first = create_offer(client, driver_token, order["id"], price=450)
    assert first.status_code == 201

    second = create_offer(client, driver_token, order["id"], price=400)

    assert second.status_code == 409
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Offer)) == 1


# --- 7. Отклик от имени пассажира --------------------------------------------


def test_07_create_offer_by_passenger_forbidden(client):
    """Пассажир не может откликнуться на заказ — 403 и в БД ничего нет."""
    passenger_token = get_token(client, "ivan_passenger", "passenger")
    order = create_order(client, passenger_token)

    response = create_offer(client, passenger_token, order["id"])

    assert response.status_code == 403
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Offer)) == 0


# --- 8. Новый заказ приходит водителю через SSE ------------------------------


def test_08_receive_new_order_via_sse(client):
    """Водитель, подключённый к /stream, получает событие new_order."""
    passenger_token = get_token(client, "ivan_passenger", "passenger")
    driver_token = get_token(client, "petr_driver", "driver")

    with client.stream("GET", f"/stream?token={driver_token}") as stream:
        assert stream.status_code == 200
        # Водитель уже слушает поток — теперь пассажир создаёт заказ.
        order = create_order(client, passenger_token)
        events = read_sse_events(stream, ["new_order"])

    assert events["new_order"] == {
        "id": order["id"],
        "from_point": ORDER["from_point"],
        "to_point": ORDER["to_point"],
        "price": ORDER["price"],
    }


# --- 9. Выбор водителя пассажиром --------------------------------------------


def test_09_accept_driver_offer(client):
    """После выбора водителя заказ в статусе assigned и закреплён за откликом."""
    passenger_token = get_token(client, "ivan_passenger", "passenger")
    driver_token = get_token(client, "petr_driver", "driver")
    order = create_order(client, passenger_token)
    offer = create_offer(client, driver_token, order["id"]).json()

    response = client.post(
        f"/orders/{order['id']}/offers/{offer['id']}/accept",
        headers=auth(passenger_token),
    )

    assert response.status_code == 200
    assert response.json()["status"] == "assigned"
    assert response.json()["assigned_offer_id"] == offer["id"]

    with SessionLocal() as db:
        saved_order = db.get(Order, order["id"])
        saved_offer = db.get(Offer, offer["id"])
        assert saved_order.status == OrderStatus.assigned
        assert saved_order.assigned_offer_id == offer["id"]
        assert saved_offer.status == OfferStatus.accepted


# --- 10. Уведомление остальных водителей через SSE ---------------------------


def test_10_notify_other_drivers_via_sse(client):
    """Водитель, чей отклик не выбрали, узнаёт об этом по SSE."""
    passenger_token = get_token(client, "ivan_passenger", "passenger")
    chosen_token = get_token(client, "petr_driver", "driver")
    other_token = get_token(client, "sergey_driver", "driver")

    order = create_order(client, passenger_token)
    chosen_offer = create_offer(client, chosen_token, order["id"], price=450).json()
    other_offer = create_offer(client, other_token, order["id"], price=500).json()

    # Второй водитель слушает поток, пока пассажир выбирает первого.
    with client.stream("GET", f"/stream?token={other_token}") as stream:
        assert stream.status_code == 200
        accept = client.post(
            f"/orders/{order['id']}/offers/{chosen_offer['id']}/accept",
            headers=auth(passenger_token),
        )
        assert accept.status_code == 200
        events = read_sse_events(stream, ["offer_decision", "order_closed"])

    # Отклик второго водителя отклонён, заказ для остальных закрыт.
    assert events["offer_decision"] == {
        "order_id": order["id"],
        "offer_id": other_offer["id"],
        "accepted": False,
    }
    assert events["order_closed"] == {"order_id": order["id"], "reason": "assigned"}


# --- 11. Отмена заказа пассажиром --------------------------------------------


def test_11_cancel_order_by_passenger(client):
    """Заказ становится cancelled, новые отклики после отмены запрещены."""
    passenger_token = get_token(client, "ivan_passenger", "passenger")
    driver_token = get_token(client, "petr_driver", "driver")
    order = create_order(client, passenger_token)

    response = client.post(f"/orders/{order['id']}/cancel", headers=auth(passenger_token))

    assert response.status_code == 200
    assert response.json()["status"] == "cancelled"

    with SessionLocal() as db:
        assert db.get(Order, order["id"]).status == OrderStatus.cancelled

    # После отмены откликнуться уже нельзя.
    late_offer = create_offer(client, driver_token, order["id"])

    assert late_offer.status_code == 409
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Offer)) == 0
