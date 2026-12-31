# Harness của đội (thư mục vjpel/)

Đây là khung cơ bản để cả đội viết tiếp, chưa có cách làm riêng cho từng dạng bài.
Lớp để truyền cho `track2` là `vjpel.agent:VjpelAgent`. `Makefile` đã đặt sẵn lớp này.

## Cách chạy

```bash
make check                              # model giả, không tốn token
make run TASK=d2.tra-nhieu-ma.s0004     # một task ví dụ, có điểm
make examples                           # cả 6 task ví dụ, có điểm
make batch ID=b0001 N=4                 # chạy chính thức
```

Kết quả nằm trong `jobs/<tên job>/<tên task>__<mã>/`.
Muốn biết model đã làm gì, đọc `agent/trajectory.json` trong thư mục đó.

## Vòng lặp

1. Gửi đề và danh sách công cụ cho model.
2. Model chọn công cụ, harness chạy công cụ đó trong container của task.
3. Gửi kết quả lại cho model, ghi `trajectory.json`.
4. Lặp tới khi model gọi `finish`, hết số bước, hoặc gần hết giờ.

## Các file

- `vjpel/config.py`: lớp `Config`, mọi con số chỉnh được.
- `vjpel/agent.py`: `SYSTEM_PROMPT`, vòng lặp, rút gọn lịch sử, ghi `trajectory.json`.
- `vjpel/llm.py`: gọi gateway, giới hạn số request, đổi model và gửi lại khi lỗi.
- `vjpel/container.py`: lớp `Container`, phần chung của mọi công cụ (chạy lệnh, lấy ảnh, gọi script trong container).
- `vjpel/tools.py`: lớp `Toolbox`, chọn bộ công cụ cho từng đề và gọi chúng.
- `vjpel/schemas.json`: khai báo của mọi công cụ gửi cho model.
- `vjpel/documents.py`: `read_doc`, `view_image`.
- `vjpel/web_tools.py`: `web_get`, `web_post`.
- `vjpel/computer_use/desktop.py`: `computer_action` (danh sách rỗng là chỉ chụp màn hình).
- `vjpel/in_container/`: script và gói `openpyxl` được chép vào container của đề. Vòng 2 không có mạng để cài thêm.
- `vjpel/selfcheck.py`: kiểm tra bằng model giả (`make check`).
- `scripts/check_documents.py`: đọc thử mọi tài liệu của đề, không có mạng (`make check-docs`).

## Bộ công cụ theo loại đề

- Mọi đề: `run_shell`, `read_doc`, `view_image`, `finish`.
- Đề có màn hình: thêm `computer_action`, không có công cụ web.
- Đề còn lại: thêm `web_get`, `web_post`.

Địa chỉ API màn hình, file token và `DISPLAY` được đọc từ đề bài (`find_screen`), không ghi trong code.

## Đổi model, số bước, thời gian

- File: `vjpel/config.py`, lớp `Config`.
- Khung chọn model theo tên, không theo vị trí trong `VNPTAI_MODELS`. Mỗi task giữ một model, chỉ đổi khi model đó báo lỗi.
- `main_model`: model cho đề không có màn hình (`v-swift`).
- `screen_model`: model cho đề có màn hình (`v-pro`, bấm chính xác nhất khi đo).
- `model_cooldown`: số giây một model nghỉ sau khi báo lỗi, trong lúc đó các model khác trả lời.
- `model_params`: tham số riêng từng model, ví dụ `{"v-pro": {"reasoning_effort": "medium"}}` để bật suy luận.
- `max_steps`, `time_budget`: mỗi task bị dừng ở giây 600, nên khung tự dừng ở giây 540.
- `max_history`: số ký tự lịch sử giữ lại. `v-swift` và `v-pro` chỉ có 64K token ngữ cảnh.

## Thêm một công cụ

1. Viết hàm `async` trả về `ToolResult` trong lớp phù hợp, dùng `self.container` để chạy lệnh.
2. Thêm hàm vào danh sách `tools` trong `Toolbox.__init__`.
3. Khai báo trong mục `tools` của `schemas.json`, tên và tham số trùng với hàm. `make check` báo lỗi nếu lệch.

Mục `common` là tham số chung của mọi công cụ. `thought` bắt model ghi suy nghĩ trước mỗi bước, hàm không nhận nó.

Công cụ gặp lỗi thì cứ để lỗi nổi lên: `Toolbox.call` đổi lỗi thành chữ và gửi lại cho model.

## Thêm một loại màn hình

Viết lớp có `screenshot_command()` và `action_command(action)` như `HttpScreen`, `X11Screen`, rồi thêm vào `find_screen`.

## Lưu ý

- Bài màn hình phải làm qua ảnh chụp, chuột và bàn phím. Đi đường vòng vào dữ liệu phía sau là vi phạm thể lệ.
- Vòng 1: key của đội có 20 request/phút và 200.000 token/phút, tính chung cả ba model.
- Vòng 2: mỗi task có 30 request/phút, 300.000 token/phút và 5 request đồng thời, tính chung cả ba model.
- Khung chỉ đếm request trong tiến trình của nó. Khi một người chạy batch, người khác hạn chế chạy thử.
- Không ghi đáp án hay key vào code.
- Thứ tự model trong `.env.team` có thể khác vòng 2. Muốn chạy thử giống vòng 2 thì đổi `VNPTAI_MODELS` về đúng thứ tự trên.
