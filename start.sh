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
printf 'Đang mở ứng dụng desktop...\n'
plg_error='Không mở được ứng dụng. Kiểm tra .env, quyền ghi thư mục và runtime giao diện.'
.venv/bin/python -m app.desktop
