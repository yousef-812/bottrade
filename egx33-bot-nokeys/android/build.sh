#!/usr/bin/env bash
# بناء APK لتطبيق "محترف تداول EGX33 - الشريعة" (من غير Gradle / Android Studio)
# المتطلبات: JDK 17 + Android SDK (build-tools 34 + platform 34)
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
SDK="${ANDROID_SDK:-/workspace/androidsdk}"
BT="$SDK/android-14"
PLATFORM="$SDK/android-34"
OUT="$HERE/build"
APK_NAME="egx33-bot-1.0.0.apk"

if [ ! -x "$BT/aapt2" ]; then
  echo "❌ مسار build-tools غير موجود: $BT" >&2
  echo "   غيّر ANDROID_SDK أو نزّل build-tools 34." >&2
  exit 1
fi

echo "▸ تنظيف"
rm -rf "$OUT"; mkdir -p "$OUT/res" "$OUT/classes" "$OUT/dex" "$OUT/gen"

echo "▸ 1/6 ترجمة الموارد (aapt2 compile)"
"$BT/aapt2" compile --dir "$HERE/res" -o "$OUT/res/res.zip"

echo "▸ 2/6 ربط الموارد والـmanifest (aapt2 link)"
"$BT/aapt2" link \
  -o "$OUT/base.apk" \
  -I "$PLATFORM/android.jar" \
  --manifest "$HERE/AndroidManifest.xml" \
  -A "$HERE/assets" \
  --java "$OUT/gen" \
  --min-sdk-version 26 \
  --target-sdk-version 34 \
  --version-code 1 \
  --version-name 1.0.0 \
  "$OUT/res/res.zip"

echo "▸ 3/6 ترجمة الجافا (javac)"
javac -source 8 -target 8 -nowarn -encoding UTF-8 \
  -bootclasspath "$PLATFORM/android.jar" \
  -classpath "$PLATFORM/android.jar" \
  -d "$OUT/classes" \
  "$HERE/java/com/egx33/bot/MainActivity.java"

echo "▸ 4/6 تحويل الكلاسز إلى DEX (d8)"
"$BT/d8" --lib "$PLATFORM/android.jar" --min-api 26 --release \
  --output "$OUT/dex" \
  "$OUT/classes/com/egx33/bot/"*.class

echo "▸ 5/6 تجميع الـAPK"
( cd "$OUT/dex" && zip -q -X "$OUT/base.apk" classes.dex )

if [ ! -f "$HERE/egx33bot.keystore" ]; then
  echo "▸ إنشاء مفتاح توقيع"
  keytool -genkeypair -keystore "$HERE/egx33bot.keystore" \
    -storepass egx332026 -keypass egx332026 -alias egx33bot \
    -dname "CN=EGX33 Bot, OU=EGX33, O=EGX33 Bot, L=Cairo, C=EG" \
    -keyalg RSA -keysize 2048 -validity 10950 >/dev/null 2>&1
fi

"$BT/zipalign" -f -p 4 "$OUT/base.apk" "$OUT/aligned.apk"
"$BT/apksigner" sign \
  --ks "$HERE/egx33bot.keystore" --ks-pass pass:egx332026 --key-pass pass:egx332026 \
  --v1-signing-enabled true --v2-signing-enabled true --v3-signing-enabled true \
  --out "$HERE/$APK_NAME" "$OUT/aligned.apk"

echo "▸ 6/6 التحقق من التوقيع"
"$BT/apksigner" verify --print-certs "$HERE/$APK_NAME" | head -6

echo ""
echo "✅ تم: $HERE/$APK_NAME"
ls -lh "$HERE/$APK_NAME"
