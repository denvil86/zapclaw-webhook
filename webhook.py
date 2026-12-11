from flask import Flask, request, jsonify
import requests, os, json, re

app = Flask(__name__)
API = "https://api.zapclaw.app/api/v1/send/text"
KEY = os.environ.get("ZAPCLAW_API_KEY", "")
FROM_ENV = os.environ.get("ZAPCLAW_FROM", "")


def log(*args):
    print(*args, flush=True)


def walk(obj):
    if isinstance(obj, dict):
        yield obj
        for value in obj.values():
            yield from walk(value)
    elif isinstance(obj, list):
        for item in obj:
            yield from walk(item)


def find_value(payload, keys):
    for key in keys:
        for node in walk(payload):
            value = node.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
            if isinstance(value, (int, float)):
                return str(value)
    return ""


def clean_phone(value):
    value = str(value or "").split("@")[0].split(":")[0]
    return re.sub(r"[^0-9]", "", value)


def business_number(payload):
    if FROM_ENV:
        return clean_phone(FROM_ENV)
    for node in walk(payload):
        account = node.get("account")
        if isinstance(account, dict):
            number = clean_phone(account.get("display_phone_number"))
            if number:
                return number
    return clean_phone(find_value(payload, ["display_phone_number"]))


def is_status_event(payload):
    for node in walk(payload):
        for key in ("type", "event", "eventType", "event_type"):
            value = node.get(key)
            if isinstance(value, str) and "status" in value.lower():
                return True
        message = node.get("message")
        if isinstance(message, dict) and "status" in message:
            if not any(message.get(k) for k in ("text", "body", "content", "caption")):
                return True
    return False


def reply(business_from, to, text):
    if not KEY:
        log("ZAPCLAW_API_KEY ausente; resposta nao enviada para", to)
        return
    body = {"from": business_from, "to": to, "text": text}
    log("ZapClaw API envio:", json.dumps(body, ensure_ascii=False))
    try:
        resp = requests.post(API, headers={"X-API-Key": KEY}, json=body, timeout=10)
        log("ZapClaw API resposta:", resp.status_code, resp.text[:1000])
    except Exception as exc:
        log("ZapClaw API erro:", repr(exc))


@app.get("/")
def health():
    return jsonify(ok=True)


@app.post("/webhook")
def hook():
    payload = request.get_json(silent=True)
    if payload is None:
        payload = request.form.to_dict() or {"raw": request.get_data(as_text=True)}
    log("WEBHOOK PAYLOAD:", json.dumps(payload, ensure_ascii=False, default=str)[:4000])
    if is_status_event(payload):
        log("WEBHOOK IGNORADO: message.status")
        return jsonify(ok=True, ignored="message.status")
    text_raw = find_value(payload, ["text", "body", "message", "content", "caption"])
    to = clean_phone(find_value(payload, ["from", "phone", "wa_id", "sender", "remoteJid", "chatId", "author"]))
    business_from = business_number(payload)
    log("WEBHOOK EXTRAIDO:", json.dumps({"business_from": business_from, "from": to, "text": text_raw}, ensure_ascii=False))
    text = text_raw.lower()
    if "alug" in text:
        answer = "Perfeito! Qual bairro ou região você procura e qual é sua renda ou orçamento mensal aproximado?"
    elif "compr" in text:
        answer = "Perfeito! Qual bairro ou região você procura e qual é seu orçamento aproximado?"
    elif "opç" in text or "opc" in text:
        answer = "Claro! Me diga bairro/região e orçamento aproximado que envio até 3 opções."
    else:
        answer = "Olá! Sou o Denis. Você quer comprar ou alugar um imóvel?"
    if to and text_raw:
        reply(business_from, to, answer)
    else:
        log("WEBHOOK SEM RESPOSTA: remetente ou texto nao encontrado")
    return jsonify(ok=True)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8080)))
