# ☁️ រដ្ឋា & បុប្ផា AI — បង្ហោះលើ Cloud (Render / Railway) + Google Play Store

## ១. ដាក់ក្នុង GitHub (Private repository)
ដាក់ឯកសារទាំងអស់ក្នុង Folder នេះចូល GitHub។ `.gitignore` បិទមិនឱ្យ `ratha_config.json` (Key) ឡើងទៅ GitHub។
**កុំដាក់ API Key ក្នុងកូដ ឬក្នុង GitHub ជាដាច់ខាត។**

## ២. Render (render.com)
1. New → **Blueprint** → រើស Repository (ប្រើ `render.yaml` ស្វ័យប្រវត្តិ)
   ឬ New → **Web Service** → Build: `pip install -r requirements.txt` · Start: `python -u ratha_server.py --cloud`
2. Environment → បញ្ចូល៖
   | ឈ្មោះ | តម្លៃ |
   |---|---|
   | `GEMINI_API_KEY` | Key ពី aistudio.google.com |
   | `ANTHROPIC_API_KEY` | (ស្រេចចិត្ត) Claude |
   | `OPENROUTER_API_KEY` | (ស្រេចចិត្ត) — ប្រើជាអ្នកត្រួតពិនិត្យក្នុង 🧠 គិតស៊ីជម្រៅ |
   | `ADMIN_PIN` | PIN សម្រាប់ `/admin` (ឧ. 6 ខ្ទង់) |
   | `RATHA_LIMIT_PER_DEVICE` | `50` |
3. Plan **Starter** ទើបដើរ 24/7 (Free នឹងដេកក្រោយ 15 នាទីគ្មានអ្នកប្រើ ហើយភ្ញាក់យឺត ~50 វិនាទី)។
4. ចង់រក្សាចំនួនសារ/វីដេអូ Avatar ពេល Restart → Disks → Mount `/var/data` ហើយដាក់ `RATHA_DATA_DIR=/var/data`។

## ៣. Railway (railway.app)
New Project → Deploy from GitHub → Variables (ដូចខាងលើ) → Settings → Networking → **Generate Domain**។
`railway.json` + `Procfile` កំណត់ពាក្យបញ្ជាបើកឱ្យរួចហើយ។ Port យកពី `PORT` ស្វ័យប្រវត្តិ។

## ៤. ពិនិត្យ
- `https://<your-app>/healthz` → `{"ok": true}`
- `https://<your-app>/` → App បើកភ្លាម (Testers គ្មាន PIN · 50 សារ/ថ្ងៃ)
- `https://<your-app>/admin` → ម្ចាស់វាយ ADMIN_PIN

## ៥. Google Play Store (វិធីងាយ៖ TWA)
1. ចូល **pwabuilder.com** → វាយ Link Cloud → Package for stores → **Android**
   (Package ID ឧ. `com.sirathas.rathaai`) → ទាញយក `.aab` + `assetlinks.json`
2. ដាក់ខ្លឹមសារ `assetlinks.json` ក្នុង Environment `ASSETLINKS_JSON` (ឬដាក់ File `assetlinks.json` ក្បែរ ratha_server.py)
   → Server បង្ហាញវានៅ `/.well-known/assetlinks.json` (គំរូ៖ `assetlinks.example.json`)
3. Play Console → បង្កើត App → Upload `.aab` → Privacy Policy URL៖ `https://<your-app>/privacy`
   (កែ Email ក្នុង `privacy.html` មុនសិន)

### បើខ្ចប់ index.html ក្នុង APK ផ្ទាល់ (Capacitor / WebView)
បើក `index.html` ស្វែងរក `const CLOUD_SERVER_URL = '';` ហើយដាក់ Link៖
`const CLOUD_SERVER_URL = 'https://ratha-ai.onrender.com';`
គ្រប់ API ទៅ Cloud ស្វ័យប្រវត្តិ (CORS បើករួច)។

## ៦. កុំព្យូទ័រផ្ទះ (ដូចមុន)
`Start_Remote_AI.bat` នៅដើរដដែល (PIN + Key ក្នុង ratha_config.json + Cloudflare Tunnel)។
