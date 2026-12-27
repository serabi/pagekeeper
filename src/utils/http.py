# pyright: reportMissingImports=false
from flask import jsonify


def json_error(error_message, status=400, **payload):
    body = dict(payload)
    body["success"] = False
    body["error"] = error_message
    return jsonify(body), status


