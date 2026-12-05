# Trợ lý nội dung sản phẩm

Ứng dụng desktop chạy trên máy công ty, không cần đăng nhập. Từ mỗi ảnh, ứng dụng tạo tiêu đề, mô tả và từ khóa bằng tiếng Anh. Giao diện hướng dẫn bằng tiếng Việt.

## Cài cho nhân viên

Chạy **ProductListingGenerator-Setup-1.0.0.exe** trên Windows 10/11 x64 có Internet. Không cần cài Python hay quyền quản trị. Bộ cài tự cài Edge WebView2 nếu máy chưa có. Vì bộ cài chưa ký số, Windows SmartScreen có thể hiện cảnh báo: chọn **More info → Run anyway** khi nhận bộ cài từ IT.

Sau khi cài, chọn **Mở ứng dụng**, hoặc dùng biểu tượng **Trợ lý nội dung sản phẩm** trên Desktop/Start Menu. Lần đầu mở, ứng dụng tự tạo cấu hình và dữ liệu; chưa có API key vẫn mở được giao diện. Nếu WebView2 không mở được, ứng dụng mở trình duyệt: giữ hộp thoại **Đang chạy – bấm OK để thoát** mở trong lúc dùng, bấm OK khi muốn thoát.

Mặc định chương trình ở `%LOCALAPPDATA%\Programs\ProductListingGenerator`. File `.env` chứa API key, thư mục `data` chứa dữ liệu/ảnh/log và `exports` chứa Excel đều nằm cạnh exe. Giữ kín `.env`; sao lưu cả `.env`, `data` và `exports` khi đã đóng ứng dụng. Khi báo lỗi, **Gửi file data\logs\desktop.log cho IT**.

Để cập nhật, đóng ứng dụng rồi chạy Setup phiên bản mới vào cùng thư mục; API key, dữ liệu và Excel được giữ nguyên. Gỡ ứng dụng qua Windows **Settings → Apps**; mặc định giữ dữ liệu. Chỉ chọn **Yes/Có** cho câu hỏi **Xoá cả dữ liệu và API key?** nếu muốn xóa luôn chúng. Gỡ cài đặt im lặng luôn giữ dữ liệu. Cài lại vào cùng thư mục sẽ dùng lại key và dữ liệu đã giữ.

## Sử dụng: 3 bước

1. **Thêm API key:** kéo file `.txt` chứa key vào ô API key, hoặc bấm **Chọn file .txt**. Có thể thả file `.txt` ở bất kỳ đâu trong cửa sổ. Mỗi dòng một key; ứng dụng bỏ qua key trùng và báo dòng không hợp lệ. Danh sách chỉ hiện bốn ký tự cuối, trạng thái và nút xóa. Không chia sẻ file key hay `.env`.
2. **Chọn ảnh:** kéo ảnh hoặc thư mục ảnh vào ô ảnh, hoặc bấm **Chọn ảnh / Chọn thư mục**. Mỗi ảnh là một sản phẩm. Chọn **Loại sản phẩm** như Mug, Hoodie hoặc để **Auto** để tự nhận diện. PNG, JPEG và WEBP tĩnh được hỗ trợ; ảnh lỗi được báo riêng.
3. **Tạo nội dung:** bấm nút xanh **Tạo nội dung**. Ứng dụng xử lý tất cả sản phẩm chưa có kết quả hoặc bị lỗi, giữ kết quả đã xong. Loại sản phẩm đang chọn được áp dụng cho lần tạo này. Chờ thanh tiến độ; nếu sản phẩm lỗi, bấm **Thử lại**. Đọc lại nội dung và dùng **Sao chép** ở từng trường khi cần.

Bấm **Xuất Excel** để xuất mọi sản phẩm có nội dung, kể cả kết quả chưa duyệt từ dữ liệu cũ. Không cần bước duyệt. Trong desktop, file được lưu ngay vào thư mục **exports** cạnh ứng dụng và đường dẫn hiện trên màn hình. File có tên dễ nhận biết như `noi-dung-san-pham-20261205-183000.xlsx` theo giờ máy; nếu trùng tên, ứng dụng thêm `-2`, `-3`. Bấm **Mở thư mục** để mở thư mục exports trong Windows Explorer, hoặc chọn và sao chép đường dẫn. Khi debug bằng trình duyệt, file tải xuống như thông thường. File Excel giữ các ô ở dạng văn bản và chặn nội dung có thể bị hiểu thành công thức.

Khi chưa có key, ứng dụng hiện “Chưa có API key – hãy thả file .txt vào ô API key”. Khi mọi key còn dùng được đã hết lượt ngày, ứng dụng hiện “Tất cả key đã hết lượt hôm nay, app sẽ tự chạy lại sau”; để ứng dụng mở hoặc mở lại sau. Thêm key mới có lượt cũng giúp hàng đợi chạy tiếp. Key hiện **Lỗi key** cần được thay bằng key hợp lệ; nút ✕ xóa key sau khi xác nhận.

Giới hạn mặc định là **100 ảnh mỗi lần chọn**, tự chia thành các lượt tải tối đa **20 ảnh**, tối đa 10 MiB/ảnh. Các nút tạo và xuất xử lý toàn bộ danh sách, kể cả sản phẩm chưa hiện sau nút **Xem thêm sản phẩm**. Xóa sản phẩm cần xác nhận và chỉ thực hiện được khi sản phẩm không đang chờ/tạo.

## Chạy phát triển

Nhấp đúp **dev.bat** trên Windows để mở desktop kèm DevTools và log debug. Script không tự đổi chế độ mock. Đặt `GEMINI_MOCK=1` trong cấu hình thử nghiệm để dùng dữ liệu giả, không gọi Google. Có thể chạy trực tiếp:

```powershell
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m app.desktop --dev
.venv\Scripts\python.exe -m app.desktop --dev --port 8765
# Debug trong trình duyệt:
.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8765
```

Chỉ chạy một instance cho mỗi DATA_DIR; không dùng nhiều workers hoặc `--reload`. `start.bat` dành cho chạy source, cần Python 3.12 trở lên; nhân viên dùng Setup. Linux/macOS có `start.sh`, cần desktop và runtime tương thích pywebview (GTK/WebKit hoặc Qt trên Linux).

## Build bộ cài

Trên Windows x64, cài Python 3.14 x64 kèm Python launcher và Inno Setup 6 (`winget install JRSoftware.InnoSetup --scope user`). Từ repo chạy:

```bat
build.bat
```

Lệnh tạo `.venv-build`, cài requirements và PyInstaller mới nhất, chạy toàn bộ pytest offline, tải bootstrapper WebView2 chính thức vào `packaging/vendor` và xác minh chữ ký Microsoft, tạo icon/version info, build app onedir/windowed rồi chạy frozen self-check TLS/import trước khi đóng gói Inno. Kết quả ở `dist/ProductListingGenerator-Setup-<version>.exe`; app portable nằm trong `dist/ProductListingGenerator` (phải giữ nguyên cả thư mục). Version chỉ sửa tại `app/__init__.py`.

Đã xác minh với Python 3.14.2, PyInstaller 6.22.3 và pythonnet 3.2.1; không cần hạ Python. Nếu một môi trường khác có lỗi hỗ trợ Python mới, tạo lại riêng `.venv-build` bằng `py -3.13 -m venv .venv-build` (hoặc 3.12) rồi chạy `build.bat`; môi trường chạy source không bị thay đổi. Nếu thiếu ISCC, script in lệnh `winget install JRSoftware.InnoSetup`. Không commit `dist`, `build`, `.venv-build`, bootstrapper hay file `.env`.

Kiểm tra bộ cài thật trên Windows (cài vào thư mục tạm, dùng key giả và mock, không đọc `.env` repo):

```powershell
.venv-build\Scripts\python.exe scripts\verify_installer.py
```

Script kiểm tra mở lần đầu không key, PATH chỉ có Windows, ingest có launch token, hai ảnh → tạo nội dung → Excel, thông báo mở trùng, nâng cấp, gỡ im lặng và cài lại giữ dữ liệu. Evidence ở `.pytest_cache/t11-artifacts`; bản cài thử trong `%TEMP%\PLG-T11-*` được giữ để IT kiểm tra. Chi tiết tại [T11_DELIVERY.md](docs/T11_DELIVERY.md).

## Cấu hình và dữ liệu

Cấu hình nâng cao nằm trong [.env.example](.env.example); sao chép thành `.env` riêng khi cần. Không có trang admin hay API chỉnh settings/preset/prompt. Biến môi trường process ưu tiên `.env`. Đường dẫn `.env` và DATA_DIR tương đối tính từ thư mục repo khi chạy source hoặc thư mục exe khi đóng gói, độc lập với thư mục đang đứng. Key được thêm/xóa qua giao diện sẽ được ghi nguyên tử vào `.env` với quyền file riêng; không lưu key trong DB, nội dung xuất hay trình duyệt.

| Cấu hình | Mặc định | Ý nghĩa |
| --- | --- | --- |
| GEMINI_API_KEYS / GEMINI_API_KEY | trống | Nhiều key phân cách dấu phẩy hoặc xuống dòng; hỗ trợ key legacy |
| GEMINI_MOCK | 0 | 1 dùng dữ liệu giả, có nhãn MOCK; không hiểu nội dung ảnh |
| DATA_DIR | ./data | DB, ảnh, bản xuất nội bộ, lock và backup |
| APP_HOST / APP_PORT | 127.0.0.1 / 8765 | Chỉ loopback; desktop tự chọn port trống |
| APP_RPM / APP_RPD | 12 / 480 | Giới hạn cục bộ mỗi key, không vượt provider |
| PROVIDER_RPM / PROVIDER_RPD | 15 / 500 | Giới hạn mỗi key do người vận hành xác nhận |
| GEMINI_TPM_LIMIT | trống | Giới hạn token/phút mỗi key nếu biết |
| MIN_REQUEST_INTERVAL_SECONDS | 5 | Khoảng cách tối thiểu mỗi key |
| MAX_FILES_PER_UPLOAD | 100 | Từ 1 đến 100 ảnh/lần chọn; request tối đa min(20, giá trị này) |
| IMAGE_MAX_BYTES | 10485760 | Tối đa 10 MiB/file nguồn |

Giao diện luôn dùng profile mặc định `general-en` và `en-US`. Mẫu prompt nằm ở `prompts/default.md`, guardrails tại `prompts/base_guardrails.md`; các phiên bản đã lưu trong DB và snapshot của job cũ được giữ nguyên. Cấu trúc DB và engine giữ khả năng đọc dữ liệu cũ. Các runtime settings đã tồn tại từ bản trước cũng được bảo toàn; không còn HTTP editor cho những hàng này. Chi tiết service/API trong [CONTRACTS.md](docs/CONTRACTS.md).

Mock dùng `DATA_DIR/mock.sqlite3`; chế độ thật dùng `app.sqlite3`. Nên đặt DATA_DIR riêng cho thử nghiệm vì hai chế độ mặc định chỉ tách DB, không tách thư mục ảnh/xuất. Mock không tiêu quota Google. Không tự chuyển dữ liệu mock sang dữ liệu thật.

Key được dùng luân phiên, tính lượt trước mỗi lần gửi. Key hết lượt tạm sẽ chờ; key lỗi xác thực bị bỏ qua. Hạn mức ngày reset lúc 00:00 America/Los_Angeles, có DST. Con số cục bộ là ước tính; người vận hành cần xác nhận quota thực tế của từng key. Khi đóng app lúc đang gửi, job thành gián đoạn sau lần mở tiếp theo; **Thử lại** có thể tiêu thêm lượt. App không gọi Gemini khi mở trang, đọc kết quả, sao chép hay xuất Excel.

## Bảo vệ và sao lưu

Server chỉ nhận loopback đúng port, kiểm tra Host và token ngẫu nhiên theo mỗi lần chạy cho thao tác ghi. Giữ CSP, giới hạn request và file ảnh; không mở server ra LAN. DB có user local cố định để bảo toàn dữ liệu cũ; không có tài khoản đăng nhập hay session. Log khởi động ở `data/logs/desktop.log` cạnh ứng dụng, dùng UTF-8 và che bí mật.

Dừng toàn bộ ứng dụng trước khi backup/restore. Bundle chứa DB, ảnh, bản xuất nội bộ và manifest SHA256; `.env` và bản Excel ở thư mục exports cạnh app cần sao lưu riêng.

```powershell
.venv\Scripts\python.exe -m app.cli backup --dest D:\Backups\listing-backup
.venv\Scripts\python.exe -m app.cli restore --src D:\Backups\listing-backup
```

Retention mặc định 30 ngày: worker xóa ảnh gốc/processed và bản xuất nội bộ cũ, giữ thumbnail, nội dung, lịch sử và quota. Bản Excel đã sao chép vào exports cạnh app được giữ để nhân viên sử dụng. CLI từ chối backup/restore khi app đang giữ lock; không xóa lock lúc app đang chạy.

## Kiểm thử offline

```powershell
.venv\Scripts\python.exe -m pytest -q
.venv\Scripts\python.exe scripts\mock_server_smoke.py
# Kiểm tra UI và lưu Excel trong WebView2 thật (Windows, cửa sổ ẩn):
.venv\Scripts\python.exe scripts\verify_simple_desktop.py
```

Suite dùng dữ liệu tạm và fake client; live test bị bỏ qua mặc định. Smoke chạy Uvicorn thật và worker SystemClock, thêm key giả vào file cấu hình tạm, tải hai ảnh Mug, tạo kết quả và xác minh Excel hai dòng cùng bản lưu cạnh app giả lập. Nó không đọc `.env` thật và luôn dừng server sau khi xong. Evidence ở `.pytest_cache/t5-artifacts/`.

Nếu cửa sổ không mở, kiểm tra Python, Edge WebView2 Runtime, quyền ghi thư mục và desktop.log. Nếu không có kết quả, kiểm tra danh sách key; ảnh lỗi cần tải lại, sản phẩm lỗi có thể **Thử lại**. Nếu 400/403, mở lại cửa sổ để dùng đúng địa chỉ và phiên làm việc. Nếu không lưu được Excel, kiểm tra quyền ghi thư mục ứng dụng rồi bấm xuất lại. Nhân viên cần đọc lại nội dung trước khi đăng bán.
