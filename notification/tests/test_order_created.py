from pydantic import ValidationError

from model.order_created import OrderCreated


valid_payload = {
    "type": "OrderCreated",
    "order_id": "123",
    "email": "cliente@example.com",
}

event = OrderCreated.model_validate(valid_payload)
print("Mensagem válida:", event)

invalid_cases = {
    "tipo incorreto": {**valid_payload, "type": "OtherEvent"},
    "identificador vazio": {**valid_payload, "order_id": ""},
    "email em falta": {
        "type": "OrderCreated",
        "order_id": "123",
    },
}

for description, payload in invalid_cases.items():
    try:
        OrderCreated.model_validate(payload)
    except ValidationError:
        print(f"Rejeitada corretamente: {description}")
    else:
        raise AssertionError(
            f"A mensagem deveria ter sido rejeitada: {description}"
        )