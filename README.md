# ULTRON

ব্যক্তিগত AI সহকারী। বাংলা ও ইংরেজিতে কথা বলে। অফলাইনে কিছু কাজ নিজে করে, অনলাইনে AI উত্তর দেয়।

## প্রজেক্টের গঠন
```
ULTRON/
├── app/                 Android অ্যাপ (Kotlin, Jetpack Compose)
├── backend/             AI-র জন্য HTTPS সার্ভার (Python, কোনো dependency নেই)
├── PRIVACY.md           গোপনীয়তা নীতি
└── .github/workflows/   CI: backend ও Android test চালায়
```

## ১. Backend চালাও
`backend/README.md` দেখো। সংক্ষেপে: API key ও একটা লম্বা token দিয়ে `python3 server.py` চালাও, তারপর HTTPS দিয়ে সামনে রাখো।

## ২. অ্যাপ বানাও ও বসাও
1. Android Studio-তে এই ফোল্ডার খোলো এবং Gradle sync করো।
2. ফোনে Run করো। মাইক্রোফোন ও অ্যাপ তালিকার অনুমতি দাও।
3. উপরের ⚙ বাটনে যাও:
   - **Backend URL:** `https://তোমার-ডোমেইন/chat`
   - **App token:** backend-এর `ULTRON_APP_TOKEN`-এর একই মান
4. Save চাপো। এখন অনলাইনে AI উত্তর দেবে।

Token না বসালে অ্যাপ শুধু অফলাইন কাজ করবে, এটা ইচ্ছাকৃত।

## ৩. Gradle wrapper (একবারের কাজ)
এই প্যাকেজে `gradlew` স্ক্রিপ্ট নেই, কারণ সেটা Android Studio বা Gradle-এর ইনস্টলেশন থেকে তৈরি হয়। Android Studio-তে প্রজেক্ট খুললে অথবা terminal-এ `gradle wrapper` চালালে সেটা তৈরি হয়। তারপর `gradlew`, `gradlew.bat` ও `gradle/` ফোল্ডার Git-এ commit করো, যাতে CI চলে।

## ৪. Test
- **Offline command router (PC-তে, ফোন ছাড়া):** `./gradlew testDebugUnitTest`
- **Backend:** `cd backend && python3 -m unittest test_server -v`

GitHub-এ push করলে CI দুটোই নিজে থেকে চালায়।

## অফলাইনে যা করে
| কমান্ড | উদাহরণ |
|---|---|
| সময় ও তারিখ | "এখন কয়টা বাজে?" |
| অ্যাপ খোলা | "ক্রোম খোলো", "open spotify" |
| অ্যালার্ম | "কাল সকাল ৭টায় অ্যালার্ম দাও" |
| টাইমার | "৫ মিনিটের টাইমার দাও" |
| ফোন করা | "০১৭১২৩৪৫৬৭৮ নম্বরে কল করো" → "হ্যাঁ" বললে ডায়ালার খোলে |
| সাধারণ কথা | "হ্যালো", "কেমন আছো", "help" |

ফোন করার কাজে আগে নিশ্চিত করতে হয়। ULTRON নিজে কল দেয় না, শুধু ডায়ালার খুলে দেয়। আপনি কল বাটন চাপবেন।

## অনলাইনে
অন্য সব প্রশ্ন backend-এ যায় এবং AI উত্তর দেয়। অফলাইনে থাকলে প্রশ্ন জমা থাকে, এবং ইন্টারনেট ফিরলে নিজে থেকে উত্তর আসে। জমানো প্রশ্ন ও চ্যাট অ্যাপ বন্ধ হলেও থাকে।

## নিরাপত্তা
- AI provider-এর API key শুধু backend-এ থাকে, অ্যাপে কখনো না।
- App token অ্যাপের ভেতরে সংরক্ষিত থাকে। এটা শুধু ব্যক্তিগত ব্যবহারের জন্য যথেষ্ট। অ্যাপ public করলে user login লাগবে।
- Backend-এ HTTPS বাধ্যতামূলক। অ্যাপ সাধারণ HTTP কে বিশ্বাস করে না।

## এখনো যা নেই
- **Wake word ("Hey ULTRON"):** Picovoice-এর access key ও model ফাইল লাগবে, তাই আলাদা ধাপ।
- **সম্পূর্ণ অফলাইন AI:** ফোনে চলা ছোট model (যেমন MediaPipe LLM) যোগ করতে বড় ফাইল ডাউনলোড লাগবে।
- **Streaming উত্তর:** এখন পুরো উত্তর একসাথে আসে।
- **Assistant হিসেবে সেট করা, widget ও Quick Settings tile।**
- **Release signing:** APK সই করার keystore আলাদাভাবে তৈরি করতে হবে, এবং সেটা Git-এ commit করা যাবে না।
