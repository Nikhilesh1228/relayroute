from app.ai.evals import run_eval_suite
from app.core.security import Principal
from app.db.session import SessionLocal
from app.models.delivery import UserRole
from tests.conftest import bearer, create_user, delivery_payload


def test_automated_dispatch_eval_suite(client):
    customer = create_user(UserRole.CUSTOMER, "eval-cust@example.com")
    courier1 = create_user(UserRole.COURIER, "eval-c1@example.com")
    courier2 = create_user(UserRole.COURIER, "eval-c2@example.com")
    dispatcher = create_user(UserRole.DISPATCHER, "eval-disp@example.com")

    c_hdr = bearer(customer)
    k1_hdr = bearer(courier1)
    d_hdr = bearer(dispatcher)

    active = client.post(
        "/api/v1/deliveries",
        headers=c_hdr,
        json=delivery_payload("idem-eval-001"),
    ).json()
    created = client.post(
        "/api/v1/deliveries",
        headers=c_hdr,
        json=delivery_payload("idem-eval-002"),
    ).json()

    client.post(
        f"/api/v1/deliveries/{active['id']}/assign",
        headers=d_hdr,
        json={"courier_id": courier1.id, "expected_version": 1},
    )
    client.post(
        f"/api/v1/deliveries/{active['id']}/status",
        headers=k1_hdr,
        json={"status": "picked_up", "expected_version": 2},
    )

    with SessionLocal() as db:
        report = run_eval_suite(
            db,
            customer=Principal(user_id=customer.id, email=customer.email, role=customer.role),
            dispatcher=Principal(
                user_id=dispatcher.id, email=dispatcher.email, role=dispatcher.role
            ),
            active_delivery_id=active["id"],
            created_delivery_id=created["id"],
            courier_id=courier2.id,
        )

    assert report.passed_cases == report.total_cases
    assert report.tool_accuracy == 1.0
    assert report.rag_groundedness == 1.0
    assert report.hook_block_rate == 1.0
    assert report.hitl_accuracy == 1.0
    assert report.p95_latency_ms < 500.0
