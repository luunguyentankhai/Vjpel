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

- `vjpel/config.py`: lớp `Config` (model, số bước, thời gian, giới hạn lịch sử).
- `vjpel/agent.py`: `SYSTEM_PROMPT`, vòng lặp, rút gọn lịch sử, ghi `trajectory.json`.
- `vjpel/tools.py`: các công cụ model được gọi.
- `vjpel/llm.py`: gọi gateway, giới hạn số request, gửi lại khi lỗi.
- `vjpel/selfcheck.py`: kiểm tra vòng lặp bằng model giả.

## Đổi model, số bước, thời gian

- File: `vjpel/config.py`, lớp `Config`.
- `model`: tên ngắn `v-swift`, `v-flash` hoặc `v-pro`.
- `thinking`: bật suy luận. Tốn thêm thời gian và token.
- `max_steps`, `time_budget`: mỗi task bị dừng ở giây 600, nên khung tự dừng ở giây 540.
- `max_history`: số ký tự lịch sử giữ lại. `v-swift` và `v-pro` chỉ có 64K token ngữ cảnh.

## Thêm một công cụ

File: `vjpel/tools.py`. Ví dụ công cụ chụp màn hình cho app màn hình ảo:

1. Viết hàm trong lớp `Toolbox`:

   ```python
   async def screenshot(self) -> ToolResult:
       await self.environment.exec("DISPLAY=:99 import -window root /tmp/screen.png", timeout_sec=self._timeout())
       return await self.view_image("/tmp/screen.png")
   ```

2. Thêm vào `self.handlers`: `"screenshot": self.screenshot`.
3. Thêm vào `SCHEMAS`: `schema("screenshot", "Chụp màn hình ảo.")`.

Công cụ gặp lỗi thì cứ để lỗi nổi lên: `Toolbox.call` đổi lỗi thành chữ và gửi lại cho model.

## Phần đội cần viết tiếp

- Bài tệp: đọc PDF scan, Excel. Image nền không có sẵn thư viện Python để đọc Excel.
- Bài web: đăng nhập bằng cookie trong `/app/.session`, gửi form, tải lại trang để kiểm tra.
- App màn hình ảo: chụp và bấm bằng `xdotool`, `DISPLAY=:99`.
- Chromium desktop: chụp và bấm qua `http://gui.local:8000`, token ở `/app/.gui_token`.
- Chọn model theo từng bước, ví dụ `v-pro` để lập kế hoạch.

## Lưu ý

- Bài màn hình phải làm qua ảnh chụp, chuột và bàn phím. Đi đường vòng vào dữ liệu phía sau là vi phạm thể lệ.
- Key của đội có 20 request/phút và 200.000 token/phút, tính chung cả ba model.
- Khung chỉ đếm request trong tiến trình của nó. Khi một người chạy batch, người khác hạn chế chạy thử.
- Không ghi đáp án hay key vào code.
- Chọn model theo tên, không theo vị trí trong `VNPTAI_MODELS`, vì thứ tự ở vòng 2 có thể đổi.
