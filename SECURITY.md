# 🔒 Hướng Dẫn Bảo Mật - Security Guide

## ⚠️ CẢNH BÁO BẢO MẬT - SECURITY ALERT

Repository này **ĐÃ BỊ LỘ SECRETS** trên GitHub. Các keys sau đây đã bị phát hiện:

### 🚨 Keys Bị Lộ (LEAKED KEYS)

1. **Google API Key** - Đã bị lộ trong Chatbot.tsx
2. **Database Passwords** - Đã bị lộ trong .env
3. **JWT Secret Keys** - Đã bị lộ trong .env
4. **Supabase Keys** - Đã bị lộ trong .env

---

## 🔴 HÀNH ĐỘNG NGAY LẬP TỨC (IMMEDIATE ACTIONS REQUIRED)

### 1. Revoke Tất Cả Keys Bị Lộ

#### a) Google API Key
1. Truy cập [Google Cloud Console](https://console.cloud.google.com/)
2. Vào **APIs & Services** → **Credentials**
3. Tìm API key: `AIza...` (từ Chatbot.tsx)
4. Click **Delete** hoặc **Regenerate**
5. Tạo key mới và lưu vào biến môi trường

#### b) Supabase Database & Keys
1. Đăng nhập vào [Supabase Dashboard](https://supabase.com/dashboard)
2. Chọn project: `lrycytjxsufexhybzkkr`
3. **Reset Database Password:**
   - Settings → Database → Reset Password
   - Cập nhật DATABASE_URL với password mới
4. **Regenerate API Keys:**
   - Settings → API → Generate new keys
   - Cập nhật SUPABASE_ANON_KEY và SUPABASE_SERVICE_ROLE_KEY

#### c) JWT Secret Key
1. Tạo JWT secret mới (tối thiểu 64 ký tự ngẫu nhiên):
```bash
# Trên Linux/Mac:
openssl rand -base64 64

# Trên Windows PowerShell:
[Convert]::ToBase64String((1..64 | ForEach-Object { Get-Random -Maximum 256 }))
```
2. Cập nhật vào file .env

### 2. Xóa Secrets Khỏi Git History

```bash
# Sao lưu code trước khi xóa history
cd "C:\Users\Acer\Documents\HK251\Công nghệ phần mềm\BTL\Tutor-suporting-system"

# Option 1: Sử dụng git filter-repo (Khuyên dùng)
# Cài đặt: pip install git-filter-repo
git filter-repo --invert-paths --path backend/.env --force

# Option 2: Sử dụng BFG Repo-Cleaner
# Download từ: https://rtyley.github.io/bfg-repo-cleaner/
java -jar bfg.jar --delete-files .env

# Force push sau khi clean
git push origin --force --all
git push origin --force --tags
```

⚠️ **LÀM ĐIỀU NÀY SẼ THAY ĐỔI LỊCH SỬ GIT!** Thông báo cho team trước.

### 3. Cập Nhật .gitignore

File `.gitignore` đã được cấu hình đúng để bỏ qua `.env`. Đảm bảo:

```bash
# Kiểm tra .env không được track
git ls-files | grep .env

# Nếu có kết quả, xóa khỏi git:
git rm --cached backend/.env
git commit -m "Remove .env from git tracking"
```

---

## ✅ BEST PRACTICES - THỰC HÀNH TỐT

### 1. Quản Lý Secrets

#### Development Environment
```bash
# Backend
cp backend/.env.example backend/.env
# Điền thông tin thật vào .env (KHÔNG commit file này)

# Frontend
cp frontend/.env.example frontend/.env
# Điền REACT_APP_GEMINI_API_KEY vào .env
```

#### Production Environment
- Sử dụng **Railway** hoặc **Vercel** environment variables
- Không bao giờ hardcode secrets trong code
- Sử dụng secrets manager: AWS Secrets Manager, Azure Key Vault, etc.

### 2. Sử dụng Biến Môi Trường

#### Backend (Python)
```python
from app.core.config import settings

# ✅ ĐÚNG
database_url = settings.DATABASE_URL
jwt_key = settings.JWT_SECRET_KEY

# ❌ SAI
database_url = "postgresql://user:pass@host/db"
```

#### Frontend (React)
```typescript
// ✅ ĐÚNG
const apiKey = process.env.REACT_APP_GEMINI_API_KEY;

// ❌ SAI
const apiKey = "AIzaSyD...";
```

### 3. Setup Git Hooks

Tạo file `.git/hooks/pre-commit`:
```bash
#!/bin/sh

# Kiểm tra secrets trước khi commit
if git diff --cached --name-only | grep -E '\.env$|\.env\.local$|\.env\.prod$'; then
  echo "❌ Error: Attempting to commit .env file!"
  echo "Please remove .env files from your commit."
  exit 1
fi

# Scan secrets với gitleaks (optional)
if command -v gitleaks &> /dev/null; then
  gitleaks protect --staged --verbose
fi
```

### 4. Scan Secrets Định Kỳ

```bash
# Cài đặt gitleaks
# Windows: choco install gitleaks
# Mac: brew install gitleaks
# Linux: https://github.com/gitleaks/gitleaks/releases

# Scan toàn bộ repo
gitleaks detect --source . --verbose

# Scan trước khi commit
gitleaks protect --staged
```

---

## 📋 CHECKLIST HOÀN THÀNH

Sau khi xử lý xong secrets bị lộ, đánh dấu các mục sau:

- [ ] Revoke Google API Key và tạo mới
- [ ] Reset Supabase database password
- [ ] Regenerate Supabase API keys
- [ ] Tạo JWT secret mới
- [ ] Xóa secrets khỏi git history (git filter-repo)
- [ ] Force push lên GitHub
- [ ] Thông báo team về git history đã thay đổi
- [ ] Cập nhật secrets trên Railway/Vercel
- [ ] Test ứng dụng với keys mới
- [ ] Setup git hooks để prevent future leaks
- [ ] Cài đặt gitleaks hoặc GitGuardian
- [ ] Thêm GitHub secret scanning alerts

---

## 🔧 Cấu Hình Deploy

### Railway
```bash
# Cấu hình biến môi trường trên Railway dashboard:
DATABASE_URL=<new_database_url>
SUPABASE_URL=<your_url>
SUPABASE_ANON_KEY=<new_key>
SUPABASE_SERVICE_ROLE_KEY=<new_key>
JWT_SECRET_KEY=<new_secret>
```

### Vercel (Frontend)
```bash
# Cấu hình trên Vercel dashboard:
REACT_APP_API_URL=<your_api_url>
REACT_APP_GEMINI_API_KEY=<new_google_api_key>
```

---

## 📞 Liên Hệ

Nếu bạn phát hiện security issues khác, vui lòng liên hệ ngay:
- Email: [your-email@example.com]
- Create private security advisory: [GitHub Security](https://github.com/Vinhphu159874123/Tutor-suporting-system/security/advisories)

---

## 📚 Tài Liệu Tham Khảo

- [OWASP Secret Management Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Secrets_Management_CheatSheet.html)
- [GitHub Secret Scanning](https://docs.github.com/en/code-security/secret-scanning)
- [Git Filter Repo Documentation](https://github.com/newren/git-filter-repo)
- [BFG Repo Cleaner](https://rtyley.github.io/bfg-repo-cleaner/)
