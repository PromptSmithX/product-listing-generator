# Product Listing Generator

Ứng dụng nội bộ tạo **title, description và tags** từ ảnh sản phẩm bằng Gemini. Nhân viên có dữ liệu riêng; admin quản lý tài khoản, prompt/preset và quota. Kết quả luôn là bản nháp, cần người dùng kiểm tra và duyệt trước khi xuất. Không tự đăng lên sàn.

```mermaid
flowchart LR
    Browser[Trình duyệt · HTML/JS tiếng Việt] --> API[FastAPI · session/CSRF/ownership]
    API --> DB[(SQLite WAL · jobs/revisions/quota/audit)]
    API --> Files[DATA_DIR · ảnh riêng và exports]
    DB --> Worker[1 worker · limiter bền vững]
    Files --> Worker
    Worker --> Gemini[Gemini hoặc offline mock]
    Gemini --> Worker
    Worker --> DB
```

## Chạy lần đầu trên Windows

Python **3.12 trở lên** (launcher tìm 3.14 → 3.13 → 3.12), Windows hoặc Linux/macOS, trình duyệt hiện đại. Lần cài cần Internet để tải `requirements.txt`; chế độ mock sau khi cài không gọi Gemini. Máy chủ cần quyền ghi thư mục dự án và DATA_DIR.

1. Cài Python từ python.org, bao gồm Windows Python launcher (`py`). Giải nén/clone dự án vào thư mục riêng.
2. Nhấp đúp `start.bat` hoặc chạy từ bất kỳ thư mục hiện tại nào. Script tạo `.venv`, cài dependencies, chép `.env.example` sang `.env` và tiếp tục thiết lập ngay lần đầu. Những lần sau chỉ cài dependencies khi SHA-256 của `requirements.txt` khác dấu lưu trong `.venv/.requirements.sha256`.
3. Khi chưa có key và đang chạy thật, cửa sổ hỏi: `Dán GEMINI_API_KEY rồi Enter (gõ M để chạy chế độ MOCK thử nghiệm):`. Key không hiện khi nhập và được lưu vào `.env` bằng thay thế file nguyên tử với quyền truy cập hạn chế; gõ `M` lưu `GEMINI_MOCK=1`. Có thể Enter để thêm key sau trong **Quản trị → API key**; chế độ không tương tác cũng khởi động được khi chưa có key, hàng đợi chờ đến khi thêm key. Có thể tự sửa `.env` trước khi chạy; xác nhận quota thực tế và giữ `APP_HOST=127.0.0.1` khi chỉ dùng trên máy.
4. Script tự tạo `APP_SECRET_KEY` nếu trống, chạy `python -m app.cli migrate`, sao lưu DB trước migration đang chờ trên DB có dữ liệu. Nếu chưa có admin hoạt động, script hướng dẫn và chạy tương tác `python -m app.cli create-admin`.
5. Nhập username và mật khẩu hai lần (ít nhất 10 ký tự, không hiện khi nhập). Server chạy **1 process, không reload**, trình duyệt tự mở tại `http://127.0.0.1:8765`. Dùng Ctrl+C để dừng và chờ worker kết thúc.

Cửa sổ Windows hiển thị lý do và chờ nhấn phím khi khởi động thất bại; sau khi máy chủ dừng cũng chờ nhấn phím để bạn đọc thông báo.

Không có mật khẩu mặc định. Tạo admin thủ công hoặc đặt lại mật khẩu:

```powershell
.venv\Scripts\python.exe -m app.cli create-admin
.venv\Scripts\python.exe -m app.cli reset-password --username admin
```

Đặt lại mật khẩu thu hồi các session cũ. Không truyền mật khẩu qua command line. `.env` chứa bí mật; không chia sẻ, không commit. Có thể tự tạo secret bằng `python -c "import secrets; print(secrets.token_urlsafe(48))"` rồi điền vào `.env`; launcher không in secret.

## Linux/macOS

```bash
chmod +x start.sh
./start.sh
# Lần đầu dán API key hoặc gõ M tại lời nhắc
```

Script dùng Python ≥3.12 và `.venv/bin/python`, các bước giống Windows, có lưu hash dependencies và chờ Enter khi kết thúc trong terminal tương tác. Nếu bản Linux thiếu `venv`/`pip`, cài gói tương ứng của hệ điều hành. Trên máy không có desktop, tự mở URL trên máy khách; việc tự mở trình duyệt có thể không khả dụng.

## Mock và cấu hình

`GEMINI_MOCK=1` dùng FakeGeminiClient, hiển thị **MOCK MODE**, lưu DB riêng `DATA_DIR/mock.sqlite3`; chế độ thật dùng `DATA_DIR/app.sqlite3`. Mock không hiểu ảnh và không sử dụng quota Google. Nên đặt `DATA_DIR=./data/mock-demo` để tách cả ảnh/export; hai chế độ mặc định chỉ tách DB, không tách thư mục ảnh. Users/admin cũng riêng theo DB. Tắt mock không chuyển tài khoản hay dữ liệu sang DB thật.

Mọi khóa cấu hình trong [.env.example](.env.example); biến môi trường của process ưu tiên hơn `.env`. Các giá trị dưới đây là mặc định nội bộ, cần xác nhận quota thực tế trong AI Studio, không phải cam kết quota/giá của Google.

| Khóa | Mặc định | Ý nghĩa |
| --- | --- | --- |
| GEMINI_API_KEYS | trống | Danh sách trên server, ví dụ `GEMINI_API_KEYS=key1,key2,key3`; nhận dấu phẩy hoặc xuống dòng |
| GEMINI_API_KEY | trống | Tương thích cấu hình cũ; gộp vào cuối danh sách, loại trùng |
| GEMINI_MODEL | gemini-3.1-flash-lite | Model cố định |
| GEMINI_PROJECT_LABEL | internal-free-project | Nhãn cho lượt gọi trước T8; lượt mới lưu mã băm của key |
| APP_HOST / APP_PORT | 127.0.0.1 / 8765 | Địa chỉ và cổng bind |
| APP_SECRET_KEY | trống trong mẫu | Bắt buộc; launcher tạo ngẫu nhiên khi trống |
| PROVIDER_RPM / PROVIDER_RPD | 15 / 500 | Giới hạn **mỗi key** do người vận hành xác nhận |
| APP_RPM / APP_RPD | 12 / 480 | Trần ứng dụng **mỗi key**; không vượt provider |
| GEMINI_TPM_LIMIT | trống | TPM **mỗi key**, tùy chọn; để trống khi chưa biết |
| QUOTA_TIMEZONE | America/Los_Angeles | Cố định Pacific, có DST |
| WORKER_CONCURRENCY | 1 | Chỉ một worker |
| MIN_REQUEST_INTERVAL_SECONDS | 5 | Khoảng cách tối thiểu giữa hai lượt dùng **cùng key** |
| MAX_ATTEMPTS | 3 | Ngân sách thử/job; lỗi quota hoặc xác thực riêng key được hoàn lại ngân sách này |
| REQUEST_TIMEOUT_SECONDS | 90 | Timeout request; timeout vẫn giữ reservation |
| IMAGE_MAX_SIDE | 1600 | Thu nhỏ cạnh dài nhất |
| IMAGE_MAX_BYTES | 10485760 | Tối đa 10 MiB/file nguồn |
| IMAGE_MAX_PIXELS | 40000000 | Giới hạn pixel trước decode |
| MAX_IMAGES_PER_PRODUCT | 4 | Tối đa ảnh cho một sản phẩm |
| MAX_FILES_PER_UPLOAD | 100 | 1–100 ảnh/lô chọn trong UI; từ chối lựa chọn vượt giới hạn |
| UPLOAD_REQUEST_FILES (hằng số, không phải khóa `.env`) | 20 | Số file/request = min(20, MAX_FILES_PER_UPLOAD); server kiểm tra và UI chia request theo số này |
| DEFAULT_LANGUAGE | en-US | Ngôn ngữ metadata mặc định |
| GEMINI_MOCK | 0 | 1 để thử offline |
| DATA_DIR | ./data | DB, ảnh, exports, worker.lock, backups |

Body cap toàn request là `IMAGE_MAX_BYTES × min(UPLOAD_REQUEST_FILES, MAX_FILES_PER_UPLOAD) + 1 MiB`, mặc định **201 MiB**, áp dụng cả khi không có Content-Length. `MAX_FILES_PER_UPLOAD=100` tương thích cấu hình spec: UI cho chọn tối đa 100 ảnh/lô, báo lỗi trước khi upload nếu vượt giới hạn, rồi chia thành 5 HTTP requests tối đa 20 ảnh/request. Server từ chối request vượt chunk dù vẫn dưới 100 file. Nếu hạ giới hạn lô xuống dưới 20, chunk và body cap tự giảm theo. Ảnh PNG/JPEG/WEBP tĩnh mới được nhận; loại animation, ảnh lỗi và ảnh quá lớn. Ảnh được re-encode, bỏ metadata, tạo thumbnail; tổng ảnh xử lý inline ≤12 MiB/product.

Admin có thể thay APP_RPM/RPD, TPM, cap/người/ngày, retention và auto-resume; runtime settings được lưu DB và limiter áp dụng ngay, không cần khởi động lại. Runtime APP_RPM/RPD/TPM ưu tiên giá trị `.env` cho đến khi admin sửa lại. Settings khác cần restart.

## Workflow nhân viên

1. Đăng nhập; chọn profile, ngôn ngữ, loại sản phẩm và facts đã xác minh. Thêm ảnh hoặc folder; mỗi ảnh thành một sản phẩm. File lỗi được báo riêng, ảnh hợp lệ vẫn lưu.
2. Nếu nhiều ảnh cùng sản phẩm, chọn và **Gộp thành một sản phẩm**. Các sản phẩm phải cùng chủ/profile/ngôn ngữ, không có job đang chạy; nguồn có lịch sử không được gộp mất. Không tự nhóm theo filename.
3. Bấm **Tạo mục đã chọn / Tạo tất cả**. Mỗi sản phẩm dùng một request để sinh cả ba trường. UI chỉ polling server, không polling Gemini. Generate All chia nhóm tối đa 100 sản phẩm/job request.
4. **Kiểm tra** ảnh, visual evidence, title, description, tags và cảnh báo. Copy, lọc, export và chỉnh tay không gọi Gemini. Sửa title tạo revision mới và đánh dấu description/tags stale; refresh dùng title hiện tại trong DB và giữ nguyên title sau xử lý. Có thể chỉnh cả description/tags rồi xác nhận nhất quán để bỏ stale mà không gọi API.
5. Bấm **Tạo lại Description & Tags** sau khi xác nhận thêm request. Nếu ảnh đã hết retention, upload ảnh lại; evidence không bỏ qua điều kiện ảnh còn khả dụng.
6. Kiểm tra nội dung; xác nhận cảnh báo nếu có, rồi **Duyệt nội dung**. Bản stale hoặc có lỗi cứng không duyệt được. Chỉnh nội dung sau duyệt sẽ tạo nháp mới.
7. **Xuất file** CSV/XLSX/JSON: mặc định chỉ revision hiện tại đã duyệt, không stale, không lỗi. Có tùy chọn bao gồm draft và status. CSV có UTF-8 BOM để Excel đọc đúng tiếng Việt; XLSX dùng ô text, giá trị có thể thành công thức trong spreadsheet được thêm dấu `'`. JSON giữ nguyên chuỗi dữ liệu và mảng tags, không phải file spreadsheet.

Cache chỉ dùng kết quả **đã duyệt, hiện tại, không stale/lỗi**, cùng chủ sở hữu và toàn bộ input key (ảnh theo thứ tự, facts, profile/version, prompt, model, ngôn ngữ, mode/title). Cache hit tạo **nháp mới**, không tăng api_attempts và không tự duyệt. Chọn force/regenerate có xác nhận để bỏ qua cache. Không có cache chung giữa nhân viên.

## Quota, lỗi và khởi động lại

Limiter đếm riêng theo mã key/model, ghi `api_attempts` **trước** mỗi request, kể cả Test API/retry/timeout. Không hoàn quota khi hủy hoặc không rõ kết quả. SDK retry đã tắt; app retry có backoff cho lỗi tạm thời, tối đa 3 lượt thuộc ngân sách thử. Lỗi 429/quota/xác thực riêng key vẫn tính quota và giữ bản ghi attempt, nhưng giảm lại `jobs.attempts` một lượt để không tiêu ngân sách của job. Các key được dùng luân phiên; key 429 chờ Retry-After/backoff, key hết quota ngày chờ reset, key lỗi xác thực bị vô hiệu hóa. Nếu có key khác sẵn sàng, job thử lại sau khoảng 1 giây, kể cả Test API. Queue chỉ tự tạm dừng vì xác thực khi mọi key đều bị vô hiệu hóa; lỗi model vẫn tạm dừng toàn bộ. Admin có thể pause/resume/reset circuit; các thao tác này không xóa quota.

RPM là cửa sổ trượt 60 giây cộng khoảng cách tối thiểu 5 giây **mỗi key**; worker xử lý tuần tự, luân phiên người dùng. RPD reset vào **00:00 America/Los_Angeles**, đổi theo DST (thường 14:00/15:00 giờ Việt Nam). UI hiển thị thời điểm reset, tổng lượt đã dùng và giới hạn cộng từ các key sẵn sàng. Khi mọi key còn hoạt động đều hết RPD, hoặc người dùng hết cap, job chuyển waiting_quota; auto-resume có thể tắt. Cap mỗi người vẫn cộng tất cả key. External-used adjustment vẫn là một số chung theo ngày, tính vào key đầu tiên; admin chỉ tăng, không giảm. Lượt gọi cũ dùng GEMINI_PROJECT_LABEL cũng được tính vào key đầu tiên để giữ lịch sử quota.

Restart giữ nguyên reservations và trạng thái key; job đang running thành **interrupted**, không tự gửi lại vì không biết Google đã xử lý chưa. Retry interrupted phải bấm và xác nhận rõ ràng. Chỉ chạy một instance với một DATA_DIR; `worker.lock` ngăn worker thứ hai. Không dùng `--reload` hoặc nhiều Uvicorn workers. Quota UI là **ước tính cục bộ**, không phải số còn lại chính thức của Google; người vận hành cần xác nhận các key có quota độc lập và điều chỉnh giới hạn phù hợp trong AI Studio. Muốn tránh phí cần tự xác nhận Free Tier/billing của project.

Mỗi job còn có trần retry tự động theo tổng bản ghi `api_attempts`: `MAX_ATTEMPTS × max(1, số key hiện tại)`, kể cả chuyển nhanh sang key khác. Nếu lỗi quota không rõ loại (`rate_unknown`) liên tiếp đạt `3 × số key chưa bị vô hiệu hóa` và mọi key đó đều đã gặp lỗi này trong chuỗi hiện tại, circuit breaker sẽ mở. Key đang chờ tạm vẫn tính vào ngưỡng; lỗi khác hoặc một lần thành công sẽ xóa chuỗi lỗi.

## Admin, API key và prompt/preset

Admin quản lý staff, xem tất cả sản phẩm/jobs/quota/audit/export qua màn quản trị. Staff chỉ truy cập tài nguyên của mình; ID của người khác trả 404. Session cookie HttpOnly, SameSite=Lax, hết hạn 12 giờ; thao tác ghi có CSRF. Không lưu key trong browser/localStorage, DB hoặc exports. Trong **Quản trị → API key**, dán nhiều key, mỗi dòng một key (hoặc phân cách dấu phẩy); bỏ qua dòng trống và chú thích `#`, loại trùng, từ chối token dưới 20 ký tự hoặc có khoảng trắng bên trong. Danh sách chỉ hiện bốn ký tự cuối, trạng thái và lượt dùng hôm nay; có nút xóa/đặt lại trạng thái từng key. Thêm/xóa key an toàn khi queue đang chạy; request đang gọi giữ client cũ đến khi hoàn tất. Server ghi `GEMINI_API_KEYS` và xóa giá trị legacy `GEMINI_API_KEY` trong một lần thay file `.env` nguyên tử, hạn chế quyền file; audit chỉ lưu mã key. Nạp lại hoặc dán lại key bị vô hiệu hóa sẽ bật lại key đó; đặt lại trạng thái xóa cả chặn tạm thời, không xóa quota đã dùng. Không dán key vào prompt hoặc facts.

Prompt mặc định lấy từ `prompts/default.md`, bản nội dung **title v2** có guardrails chung tại `prompts/base_guardrails.md`. Version DB ban đầu là `general-en-v1` / profile v1 (v1 là số version lưu trữ, khác tên nội dung title v2). Default profile nội bộ dùng title 115–140 ký tự, 13 tags, tối đa 30 ký tự/tag; **chưa xác minh quy tắc của sàn cụ thể**.

Admin có thể preview/import `.md`/`.txt` UTF-8, lưu prompt version, tạo preset version và rollback bằng **version mới**. Biến được phép: `{{language}}`, `{{marketplace}}`, `{{title_max_chars}}`, `{{tag_target_count}}`, `{{tag_max_chars}}`, `{{description_max_chars}}`. Không hỗ trợ câu lệnh Jinja hay biến khác. Phát hiện xung đột đơn giản về số tags/giới hạn ký tự; admin vẫn cần đọc prompt. Khi chọn prompt mới cho preset, `constraints.system_prompt_version` phải khớp version prompt. Lưu prompt không tự kích hoạt preset. Sản phẩm ghim profile version khi upload; muốn dùng version mới cho sản phẩm cũ, chọn profile khác rồi chọn lại profile mong muốn khi không có job đang chạy. Job đã enqueue giữ snapshot prompt/profile/input cũ dù admin sửa version sau đó.

## Triển khai LAN và bảo mật

Mặc định chỉ localhost. Trong LAN tin cậy, cấu hình host bind phù hợp và firewall chỉ cho IP/subnet cần dùng. **Không mở port trực tiếp ra Internet** và không port-forward router. Khuyến nghị HTTPS reverse proxy (Caddy/Nginx/IIS) trước Uvicorn bind `127.0.0.1`; proxy HTTPS chuyển `X-Forwarded-Proto: https` và chỉ tin proxy được chỉ định. Uvicorn mặc định tin proxy loopback; không dùng `--forwarded-allow-ips '*'` trên mạng không tin cậy.

Cookie đặt **Secure** khi request được nhận diện HTTPS; kiểm tra Secure trong DevTools sau cấu hình reverse proxy. Với HTTP localhost, cookie không Secure để có thể đăng nhập; HTTP LAN không mã hóa mật khẩu/session. Giữ CSP mặc định, không bật CORS rộng, không mount DATA_DIR thành static. Hạn chế quyền `.env`, DATA_DIR và backup cho tài khoản server; trên Windows key update dùng ACL riêng, POSIX dùng mode 600. Backup chứa tài khoản/session và ảnh riêng, cần cất an toàn; `.env` cần sao lưu riêng, không nằm trong bundle.

## Backup, restore và retention

**Dừng toàn bộ server, chờ worker kết thúc** trước cả backup lẫn restore; CLI từ chối nếu worker lock đang giữ. Không chỉ pause queue vì HTTP upload/edit vẫn có thể thay dữ liệu. Bundle là thư mục gồm `database.sqlite3`, `images/` (gồm thumbnail), `exports/`, `manifest.json` có SHA256. SQLite backup API gom cả WAL; thư mục được copy trong lúc server đã dừng để nhất quán với DB. Không copy riêng file DB đang chạy. Không sửa file trong bundle.

```powershell
.venv\Scripts\python.exe -m app.cli backup --dest D:\Backups\listing-2026-12-04
.venv\Scripts\python.exe -m app.cli restore --src D:\Backups\listing-2026-12-04
# Linux/macOS: thay interpreter bằng .venv/bin/python
```

Không truyền `--dest` sẽ tạo thư mục mới trong `DATA_DIR/backups/`. Restore xác minh checksum, integrity và foreign keys, yêu cầu cùng mock/real mode, thay cả DB/ảnh/exports. Giữ backup trước restore; không mất audit/quota trong roundtrip. Phiên bản DB mới hơn app không được hạ cấp; dùng cùng release khi restore. Helpers `app.db.backup/restore` và backup tự động trước migration **chỉ DB**; dùng CLI bundle cho khôi phục đầy đủ ảnh. Không có backup UI.

Retention mặc định 30 ngày (admin có thể đổi/tắt). Worker cleanup mỗi ngày UTC: xóa ảnh gốc/processed của sản phẩm cũ không có active job và export file cũ; giữ thumbnail, revision, jobs, api_attempts, audit và bản ghi export. Ảnh bị purge trả 410 ở full route và chặn generate/refresh với `422 images_required`; export file đã purge trả 404. Cleanup không xóa backup bundles; người vận hành tự quản lý backup/dung lượng.

## Kiểm thử và xử lý sự cố

```powershell
.venv\Scripts\python.exe -m pytest -q
.venv\Scripts\python.exe scripts\mock_server_smoke.py
```

Suite mặc định offline, không dùng quota/network Gemini; E2E dùng app thật, FakeClock, FakeGeminiClient và Worker.run_once. Mock smoke khởi động Uvicorn thật trên cổng localhost ngẫu nhiên với DATA_DIR tạm, kiểm tra HTTP workflow và worker SystemClock cách nhau ≥5 giây, rồi dừng server. Evidence nằm tại `.pytest_cache/t5-artifacts/` (không commit).

Live smoke **tùy chọn**, chưa chạy trong delivery: đặt `RUN_LIVE_GEMINI=1`, `GEMINI_API_KEY` rồi chạy `python -m pytest tests/live/test_smoke.py -q`. Test gửi **đúng một request thật** qua limiter với ảnh PNG nhỏ, không retry, dùng DB tạm; sẽ tiêu quota Google (có thể tính phí theo project). Reservation này nằm DB test, không tự cộng vào DB production; nếu dùng cùng project, admin phải reconciliation external adjustment. Không bật biến opt-in trong CI thường.

| Hiện tượng | Cách xử lý |
| --- | --- |
| Không tìm thấy Python | Cài Python ≥3.12 kèm launcher/venv; kiểm tra `py -3.14 --version` hoặc `python3 --version` |
| Script dừng sau tạo `.env` | Sửa cấu hình rồi chạy lại; đây là bước cài lần đầu |
| Invalid configuration / startup stopped | Kiểm tra secret không trống, quota APP ≤ PROVIDER, concurrency 1 và MAX_FILES_PER_UPLOAD trong 1–100; không gửi `.env` cho người khác |
| Không có admin / quên mật khẩu | Dùng create-admin/reset-password tương tác trong đúng chế độ DB |
| 401/403 | Đăng nhập lại/kiểm tra role; session 12h hoặc tài khoản bị khóa |
| 409 khi sửa/duyệt | Reload revision mới nhất; xử lý stale/active job trước |
| 413 / 422 ảnh | UI chọn ≤MAX_FILES_PER_UPLOAD ảnh/lô và tự chia request ≤20 (hoặc giới hạn lô thấp hơn); giảm kích thước, dùng PNG/JPEG/WEBP tĩnh; upload lại nếu đã purge |
| Queue không chạy | Kiểm tra pause/circuit/backoff/quota, key/model, worker_running, instance khác giữ worker.lock; không xóa lock file khi server đang chạy |
| Interrupted sau restart | Kiểm tra có kết quả mới chưa, chỉ retry khi chấp nhận khả năng tốn thêm quota |
| 429/remaining khác AI Studio | Kiểm tra trạng thái từng key, chờ reset/backoff và đối chiếu quota thực tế; cập nhật external-used adjustment |
| Export rỗng / download 404 | Duyệt bản hiện tại không stale/lỗi; file quá retention thì export lại |
| Backup bị từ chối | Dừng server hoàn toàn, dùng thư mục đích mới, không đặt trong images/exports; kiểm tra mode và checksum khi restore |

Các tính năng P1 **chưa triển khai**: Title-First mode C, shared workspace cache, backup UI, throughput reports, verified marketplace presets. Chưa chạy test Gemini thật; khả năng/tier/quota thực tế cần xác nhận riêng. Giới hạn khác: SQLite và worker chỉ phù hợp một máy/instance, quota cục bộ là ước tính, kiểm tra xung đột prompt chỉ heuristic, không đảm bảo pháp lý/IP hay độ đúng của metadata; người duyệt chịu trách nhiệm kiểm tra ảnh và facts.
