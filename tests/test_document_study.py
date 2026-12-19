import base64
from io import BytesIO
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pypdf import PdfWriter

from app.companion.document_study import DocumentReadError, client_document, extract, submit_document
from clients.sync.control import Control


def test_scanned_page_reports_missing_text():
    pdf = PdfWriter()
    pdf.add_blank_page(100, 100)
    buffer = BytesIO()
    pdf.write(buffer)
    with pytest.raises(DocumentReadError, match="没有可提取文字"):
        extract(buffer.getvalue(), "scan.pdf")


def test_client_document_queues_once_with_original(tmp_path):
    control = Control(tmp_path / "control.db")
    link = SimpleNamespace(control=control, lock=control.lock, data=tmp_path, channel_enabled=lambda: True)
    raw = "样本只有六盆。".encode("gb18030")
    item = dict(id=str(uuid4()), at=1700000000, name="观察.txt", scene="together",
                data=base64.b64encode(raw).decode())
    submit_document(link, item)
    submit_document(link, item)
    _, body = control.claim()
    assert body["text"] == "[文档]观察.txt"
    assert extract(client_document(tmp_path, body["document"]).read_bytes(), item["name"]) == "样本只有六盆。"
    assert control.claim() is None
