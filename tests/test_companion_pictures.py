import base64
from io import BytesIO
from types import SimpleNamespace

import pytest
from PIL import Image

from app.qq.models import ImageRef
from app.vision.recognize import VisionService
from clients.sync.pictures import picture_path, store_picture, validate_pictures


@pytest.mark.asyncio
async def test_original_and_composite_survive_retries_and_are_read_by_vision(tmp_path):
    def encoded(color):
        fp=BytesIO()
        Image.new("RGB",(8,6),color).save(fp,"PNG")
        return fp.getvalue()
    data=encoded("white")
    composite=encoded("green")
    def upload(b):return store_picture(tmp_path,base64.b64encode(b).decode())
    a,b=upload(data),upload(composite)
    validate_pictures(tmp_path,{"picture":b,"original":a})
    assert upload(data)==a and len(list(picture_path(tmp_path,a).parent.iterdir()))==2
    vision=object.__new__(VisionService)
    vision.settings=SimpleNamespace(data_dir=tmp_path)
    assert await vision.fetch_original(ImageRef(companion_picture=b))==composite
    assert await vision.fetch_original(ImageRef(companion_picture=a))==data
    for bad in ("../../data","0"*64):
        with pytest.raises(ValueError):
            validate_pictures(tmp_path,{"picture":bad})
    with pytest.raises(ValueError):
        upload(b"broken")
