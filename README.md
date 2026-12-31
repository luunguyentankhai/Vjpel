# Vjpel - harness Track 2, vòng 2

Lớp agent: `vjpel.agent:VjpelAgent` (khai báo trong `submission.json`).

## Nội dung

| File | Nội dung |
|---|---|
| `vjpel/` | Mã nguồn harness, khớp từng file với `/harness/vjpel` trong image |
| `Dockerfile`, `.dockerignore` | Dùng để dựng image nộp |
| `pyproject.toml` | Danh sách thư viện (`harbor==0.27.0`) |
| `submission.json` | Đường dẫn import của lớp agent |
| `bao_cao_ky_thuat.pdf` | Báo cáo kỹ thuật |

## Dựng image từ mã nguồn

Cần Docker và mạng để tải thư viện. Chạy ở thư mục chứa `Dockerfile`:

```bash
docker build --platform linux/amd64 --provenance=false -t vjpel:v1 .
```

Image dùng Python 3.12, `WORKDIR` là `/harness`, mọi thư viện đã cài sẵn.

## Kiểm tra image

Chạy harness với mô hình giả, không cần mạng và API key. Kết quả đúng là `OK`:

```bash
docker run --rm --network none --read-only --user 65534:65534 \
  --tmpfs /tmp:size=1g --tmpfs /work:size=1g -e HOME=/work \
  --cap-drop ALL --security-opt no-new-privileges --memory 4g --cpus 2 \
  -e LITELLM_LOCAL_MODEL_COST_MAP=True \
  --entrypoint python vjpel:v1 -m vjpel.selfcheck
```

## Xuất image

```bash
docker save vjpel:v1 | gzip > image.tar.gz
sha256sum image.tar.gz
```
