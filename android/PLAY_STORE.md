# Putting Redoca: PDF Text Editor on Google Play

The app was renamed from "PDF Text Editor" to "Redoca" on 12 December 2026 (version 1.0.1, version code 2). The package name `com.pdftexteditor.app` stays the same.

Everything in this folder builds. The steps below are the ones only you can do: they need your Google account, your money, or your signature.

## What has been checked, and what has not

| Checked here | Not checked yet |
|---|---|
| Debug APK and release AAB build; Android lint passes | **No real phone yet.** Everything in the next row was tried on an emulator only. |
| On an Android 14 emulator (Pixel 6 screen, x86_64), with a 2-page English letter: open through the system file picker, change a line, add text, draw and place a signature, undo, save a copy to Downloads, open the share sheet. The saved copy has the new line as real text in embedded Roboto, the old line removed, the signature as vector lines, and the original file unchanged. | Fonts on other phones: new text uses the phone's own fonts (Roboto, Noto Naskh Arabic). Only Roboto on the emulator was checked. |
| The release build stops if the AGPL source link is missing | Large or unusual PDFs on low-memory phones; password-protected PDFs; search |
| Native code is 16 KB page-aligned for 64-bit phones (a Play requirement) | Right-to-left Arabic lines edited on a device |
| Redacting a line removes only that line's text and leaves your own existing redactions alone (checked on the same MuPDF engine on the PC) | Copying all text from an edited page: the changed line comes last in reading order |
| The new design on the emulator, using a release build (R8 shrinking on, signed with a test key): start screen, the four mode tabs, light and dark theme, and the Arabic layout (mirrored right to left, Arabic labels and page counts) | The new design on small screens, tablets and large font sizes |

Fixed after the emulator test: the "Add text" tab label was cut off, the text dialog lost its "Text" and "Size (pt)" labels once a field had a value, and the end of a signature stroke could be lost. Fixed during the redesign: after using a keyboard, Android's focus highlight greyed out every page.

Before you publish, install the debug APK on a real phone (see "Try it on your phone" below) and try opening, editing, saving and sharing a few of your own PDFs.

## 1. Publish the source code (required by the AGPL)

The app uses MuPDF, which is licensed under the GNU AGPL v3. If you distribute the app, everyone who gets it must be able to get its full source code. Choose one:

- **Publish the source.** Put this repository in a public place, for example a public GitHub repository, then set the link in `android/gradle.properties`:
  `pte.sourceUrl=https://github.com/<you>/<repo>`
  The link appears in the app's About box. Check that the repository contains no personal files before you make it public.
- **Or buy a commercial MuPDF licence** from Artifex. Then the source can stay private, but you must still set `pte.sourceUrl` (for example to your website) or change the About text.

The release build refuses to run until `pte.sourceUrl` is set.

## 2. Create the upload key (once)

```
powershell -ExecutionPolicy Bypass -File android\tools\make-upload-key.ps1
```

keytool asks for a password and your name. The key is saved as `PDFTextEditor-upload.jks` in your user folder, outside this project. **Back up that file and its password.** You need them for every update.

## 3. Build the signed bundle

```
powershell -ExecutionPolicy Bypass -File android\tools\build-release.ps1
```

It asks for the key password and writes `download\Redoca-<version>.aab`. That is the file you upload.

## 4. Play Console

1. **Developer account.** Sign up at play.google.com/console. There is a one-time US$25 fee, and Google verifies your identity.
2. **Testing before production (new personal accounts).** Google requires a closed test with at least 12 testers who stay opted in for 14 days in a row before you can apply for production access. Plan for this. Friends, family or colleagues with Android phones can be testers.
3. **Create the app.** Name: Redoca: PDF Text Editor. Choose app (not game) and free or paid.
4. **Play App Signing.** Accept it. Google keeps the final signing key, and your upload key only proves the upload came from you.
5. **App content.**
   - Privacy policy: the website's `privacy.html` has an Android section. Once the website is online, paste the link to that page (fill in its date, name and contact email first). Until then, `PRIVACY.md` can be published as a web page instead (for example GitHub Pages).
   - Data safety: the app collects no data and shares no data. It has no internet permission.
   - Ads: none.
   - Target audience: adults (18+), or 13+. Not directed at children.
   - Content rating: fill in the questionnaire (a utility with no user-generated content shared online).
6. **Store listing.** Use the text below and the images in `android/store/`:
   - `icon-512.png` is the app icon (512 × 512).
   - `feature-graphic-1024x500.png` is the feature graphic.
   - `screenshots/` holds 5 phone screenshots (1080 × 1920, the 9:16 shape Play requires) from the emulator: start screen, changing a line, drawing a signature, the signed letter, and dark mode. The letter in them is a made-up sample. You can replace them with shots from your own phone.
   - `make_store_images.py` redraws the icon and feature graphic, and crops new 1080 × 2400 emulator captures to the size Play accepts: `python android\store\make_store_images.py <folder with the captures>`.
7. **Upload** the `.aab` to the closed testing track, add testers, and after 14 days apply for production.

### Things that cannot change later

- The package name `com.pdftexteditor.app` is permanent once uploaded. Change it in `android/app/build.gradle.kts` before your first upload if you want a different one, for example one based on your own domain.
- For every update, raise `versionCode` (1, 2, 3 and so on) and `versionName` in the same file.

## Store listing text

**App name (max 30 characters)**
EN and AR: Redoca: PDF Text Editor

**Short description (max 80 characters)**
EN: Change text in PDFs, add text and sign. Your files stay on your phone.
AR: غيّر نصوص ملفات PDF وأضف نصًا ووقّع. ملفاتك تبقى على هاتفك.

**Full description (EN)**
Redoca lets you change the text that is already in a PDF.

- Tap a line to change its words or its size. The new text uses a matching style (serif, sans-serif or monospace; bold or italic).
- Add new text anywhere on a page.
- Draw your signature and place it on the page.
- Find words across the document.
- Undo and redo every change.
- Open password-protected PDFs (you need the password).
- Arabic and other right-to-left text is supported.

Your original file is never changed: edits are saved as a new copy, or shared directly to another app. The app works offline, has no account and no ads, and collects no data.

Built with MuPDF. The source code is available under the GNU AGPL v3.

**Full description (AR)**
يتيح لك Redoca تغيير النص الموجود أصلًا في ملف PDF.

- اضغط على سطر لتغيير كلماته أو حجمه. يُكتب النص الجديد بنمط مشابه (بخط مذيّل أو غير مذيّل أو أحادي المسافة، عريض أو مائل).
- أضف نصًا جديدًا في أي مكان من الصفحة.
- ارسم توقيعك وضعه على الصفحة.
- ابحث عن الكلمات في المستند كله.
- تراجع عن أي تعديل أو أعده.
- افتح ملفات PDF المحمية بكلمة مرور (تحتاج إلى كلمة المرور).
- يدعم العربية وغيرها من اللغات التي تُكتب من اليمين إلى اليسار.

لا يتغيّر ملفك الأصلي أبدًا: تُحفظ التعديلات في نسخة جديدة أو تُشارك مباشرة إلى تطبيق آخر. يعمل التطبيق دون إنترنت، بلا حساب ولا إعلانات، ولا يجمع أي بيانات.

مبني على MuPDF. الشيفرة المصدرية متاحة بترخيص GNU AGPL v3.

## Try it on your phone

1. On the phone, open Settings, then About phone, and tap Build number 7 times to turn on Developer options. Then turn on USB debugging in Developer options.
2. Connect the phone by USB and allow the computer when the phone asks.
3. Run:
   ```
   %LOCALAPPDATA%\PTE-Android\sdk\platform-tools\adb.exe install -r android\app\build\outputs\apk\debug\app-debug.apk
   ```
   Or copy `app-debug.apk` to the phone and open it there (Android asks you to allow installs from that app).

To rebuild the debug APK:
```
cd android
set JAVA_HOME=%LOCALAPPDATA%\PTE-Android\jdk-17.0.21+9
%LOCALAPPDATA%\PTE-Android\gradle-8.14.3\bin\gradle.bat assembleDebug
```
