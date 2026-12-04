@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PLG_ERROR=Không thể mở thư mục ứng dụng."
cd /d "%~dp0"
if errorlevel 1 goto fail
set "PLG_PYTHON="
echo Đang tìm Python 3.12 trở lên...
for %%V in (3.14 3.13 3.12) do (
    if not defined PLG_PYTHON (
        py -%%V -c "import sys; assert sys.version_info >= (3,12)" >nul 2>&1
        if not errorlevel 1 set "PLG_PYTHON=py -%%V"
    )
)
set "PLG_ERROR=Chưa tìm thấy Python. Cài Python 3.12 trở lên kèm Windows Python launcher từ python.org."
if not defined PLG_PYTHON goto fail
if not exist ".venv\Scripts\python.exe" (
    echo Đang tạo môi trường .venv...
    %PLG_PYTHON% -m venv .venv
    if errorlevel 1 goto venv_fail
)
set "PLG_ERROR=Môi trường .venv cần Python 3.12 trở lên. Hãy tạo lại .venv."
".venv\Scripts\python.exe" -c "import sys; assert sys.version_info >= (3,12)"
if errorlevel 1 goto fail
set "PLG_ERROR=Không thể đọc requirements.txt hoặc dấu kiểm tra dependencies."
".venv\Scripts\python.exe" -c "import hashlib,pathlib,sys; p=pathlib.Path('.venv/.requirements.sha256'); digest=hashlib.sha256(pathlib.Path('requirements.txt').read_bytes()).hexdigest(); sys.exit(0 if p.exists() and p.read_text(encoding='ascii').strip()==digest else 10)"
if errorlevel 11 goto fail
if errorlevel 10 goto install
if errorlevel 1 goto fail
echo Dependencies đã khớp requirements.txt, bỏ qua cài đặt.
goto prepare

:install
echo Đang cài dependencies theo requirements.txt...
set "PLG_ERROR=Cài dependencies thất bại. Kiểm tra kết nối Internet và requirements.txt."
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto fail
set "PLG_ERROR=Không thể lưu dấu kiểm tra dependencies trong .venv."
".venv\Scripts\python.exe" -c "import hashlib,pathlib; pathlib.Path('.venv/.requirements.sha256').write_text(hashlib.sha256(pathlib.Path('requirements.txt').read_bytes()).hexdigest()+'\n', encoding='ascii')"
if errorlevel 1 goto fail

:prepare
echo Đang chuẩn bị cấu hình và API key...
set "PLG_ERROR=Chuẩn bị cấu hình thất bại. Kiểm tra .env, API key hoặc chọn GEMINI_MOCK=1."
".venv\Scripts\python.exe" -m app.launcher prepare
if errorlevel 1 goto fail
echo Đang cập nhật cơ sở dữ liệu...
set "PLG_ERROR=Không thể cập nhật cơ sở dữ liệu. Kiểm tra cấu hình và quyền ghi DATA_DIR."
".venv\Scripts\python.exe" -m app.cli migrate
if errorlevel 1 goto fail
echo Đang kiểm tra tài khoản quản trị...
set "PLG_ERROR=Chưa tạo được tài khoản admin. Chạy lại và nhập thông tin tài khoản."
".venv\Scripts\python.exe" -m app.launcher admin
if errorlevel 1 goto fail
set "APP_HOST="
set "APP_PORT="
set "PLG_ERROR=Không đọc được host và port. Kiểm tra APP_HOST và APP_PORT trong .env."
for /f "tokens=1,2" %%A in ('".venv\Scripts\python.exe" -m app.launcher address') do (
    set "APP_HOST=%%A"
    set "APP_PORT=%%B"
)
if not defined APP_HOST goto fail
if not defined APP_PORT goto fail
echo Đang khởi động ứng dụng tại %APP_HOST%:%APP_PORT%...
set "PLG_ERROR=Không mở được trình duyệt tự động. Kiểm tra quyền chạy Python."
start "" /b ".venv\Scripts\python.exe" -m app.launcher browser
if errorlevel 1 goto fail
set "PLG_ERROR=Máy chủ đã dừng do lỗi. Kiểm tra thông báo phía trên và port đang sử dụng."
".venv\Scripts\python.exe" -m uvicorn app.main:app --host %APP_HOST% --port %APP_PORT% --workers 1
if errorlevel 1 goto fail
echo Máy chủ đã dừng. Nhấn phím bất kỳ để đóng cửa sổ.
pause
exit /b 0

:venv_fail
set "PLG_ERROR=Không tạo được .venv. Kiểm tra Python và quyền ghi thư mục ứng dụng."
goto fail

:fail
echo.
echo Khởi động thất bại: %PLG_ERROR%
echo Xem thông báo phía trên để xử lý rồi chạy lại start.bat.
pause
exit /b 1
