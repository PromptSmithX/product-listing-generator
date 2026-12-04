#!/usr/bin/env bash
set -euo pipefail
plg_error='Không thể khởi động ứng dụng.'
finish() {
    local status=$?
    if (( status != 0 )); then
        printf '\nKhởi động thất bại: %s\nXem thông báo phía trên rồi chạy lại ./start.sh.\n' "$plg_error" >&2
    else
        printf '\nMáy chủ đã dừng.\n'
    fi
    if [[ -t 0 ]]; then read -r -p 'Nhấn Enter để đóng cửa sổ...' || true; fi
}
trap finish EXIT
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
plg_python=""
printf 'Đang tìm Python 3.12 trở lên...\n'
for candidate in python3.14 python3.13 python3.12 python3; do
    if command -v "$candidate" >/dev/null 2>&1 && "$candidate" -c 'import sys; assert sys.version_info >= (3,12)' 2>/dev/null; then
        plg_python="$candidate"
        break
    fi
done
plg_error='Chưa tìm thấy Python 3.12 trở lên kèm venv và pip.'
if [[ -z "$plg_python" ]]; then exit 1; fi
plg_error='Không tạo hoặc sử dụng được .venv. Kiểm tra Python và quyền ghi thư mục.'
if [[ ! -x .venv/bin/python ]]; then
    printf 'Đang tạo môi trường .venv...\n'
    "$plg_python" -m venv .venv
fi
.venv/bin/python -c 'import sys; assert sys.version_info >= (3,12)'
plg_error='Không thể đọc requirements.txt hoặc dấu kiểm tra dependencies.'
if .venv/bin/python -c "import hashlib,pathlib,sys; p=pathlib.Path('.venv/.requirements.sha256'); digest=hashlib.sha256(pathlib.Path('requirements.txt').read_bytes()).hexdigest(); sys.exit(0 if p.exists() and p.read_text(encoding='ascii').strip()==digest else 10)"; then
    printf 'Dependencies đã khớp requirements.txt, bỏ qua cài đặt.\n'
else
    plg_status=$?
    if (( plg_status != 10 )); then exit "$plg_status"; fi
    printf 'Đang cài dependencies theo requirements.txt...\n'
    plg_error='Cài dependencies thất bại. Kiểm tra kết nối Internet và requirements.txt.'
    .venv/bin/python -m pip install -r requirements.txt
    plg_error='Không thể lưu dấu kiểm tra dependencies trong .venv.'
    .venv/bin/python -c "import hashlib,pathlib; pathlib.Path('.venv/.requirements.sha256').write_text(hashlib.sha256(pathlib.Path('requirements.txt').read_bytes()).hexdigest()+'\n', encoding='ascii')"
fi
printf 'Đang chuẩn bị cấu hình và API key...\n'
plg_error='Chuẩn bị cấu hình thất bại. Kiểm tra .env, API key hoặc chọn GEMINI_MOCK=1.'
.venv/bin/python -m app.launcher prepare
printf 'Đang cập nhật cơ sở dữ liệu...\n'
plg_error='Không cập nhật được cơ sở dữ liệu. Kiểm tra cấu hình và quyền ghi DATA_DIR.'
.venv/bin/python -m app.cli migrate
printf 'Đang kiểm tra tài khoản quản trị...\n'
plg_error='Chưa tạo được tài khoản admin. Chạy lại và nhập thông tin tài khoản.'
.venv/bin/python -m app.launcher admin
plg_error='Không đọc được APP_HOST và APP_PORT trong .env.'
read -r APP_HOST APP_PORT < <(.venv/bin/python -m app.launcher address)
printf 'Đang khởi động ứng dụng tại %s:%s...\n' "$APP_HOST" "$APP_PORT"
.venv/bin/python -m app.launcher browser &
plg_error='Máy chủ đã dừng do lỗi. Kiểm tra thông báo phía trên và port đang sử dụng.'
.venv/bin/python -m uvicorn app.main:app --host "$APP_HOST" --port "$APP_PORT" --workers 1
