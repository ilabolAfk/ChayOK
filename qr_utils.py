"""QR-код и ссылка на веб-панель ЧайОК."""

import urllib.parse


def panel_url(address, password=""):
    base = str(address or "").strip().rstrip("/") or "127.0.0.1:8000"
    url = f"http://{base}/"
    password = str(password or "")
    if password:
        url += "?token=" + urllib.parse.quote(password, safe="")
    return url


def qr_matrix(text, border=2):
    """Матрица QR (True — тёмный модуль) или None, если нет библиотеки qrcode."""
    try:
        import qrcode
    except Exception:
        return None
    try:
        qr = qrcode.QRCode(
            version=None,
            error_correction=qrcode.constants.ERROR_CORRECT_L,
            box_size=1,
            border=border,
        )
        qr.add_data(str(text))
        qr.make(fit=True)
        return [[bool(cell) for cell in row] for row in qr.get_matrix()]
    except Exception:
        return None