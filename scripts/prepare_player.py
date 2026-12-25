from pathlib import Path

root = Path('app/src/main')
kt = root / 'java/org/stemdeckport/android'

def patch(path, old, new):
    s = path.read_text()
    if s.count(old) != 1:
        raise RuntimeError(f'{path}: expected one match for {old[:80]!r}')
    path.write_text(s.replace(old, new, 1))

patch(root/'AndroidManifest.xml', '    <application', '''    <uses-permission android:name="android.permission.READ_MEDIA_AUDIO" />
    <uses-permission android:name="android.permission.READ_EXTERNAL_STORAGE" android:maxSdkVersion="32" />
    <application''')
patch(Path('app/build.gradle.kts'), 'applicationId = "org.stemdeckport.android"', 'applicationId = "com.sahith.stemplayer"')
activity = kt/'ui/MainActivity.kt'
patch(activity, '    @SuppressLint("SetJavaScriptEnabled")', '''    private val audioPermission get() = if (Build.VERSION.SDK_INT >= 33)
        Manifest.permission.READ_MEDIA_AUDIO else Manifest.permission.READ_EXTERNAL_STORAGE

    private val askAudio = registerForActivityResult(ActivityResultContracts.RequestPermission()) {
        if (::web.isInitialized) web.evaluateJavascript("window.reloadLocalMusic?.()", null)
        askNotificationIfNeeded()
    }

    private fun askNotificationIfNeeded() {
        if (Build.VERSION.SDK_INT >= 33 &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) askNotifications.launch(Manifest.permission.POST_NOTIFICATIONS)
    }

    @SuppressLint("SetJavaScriptEnabled")''')
patch(activity, '''        if (Build.VERSION.SDK_INT >= 33 &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) {
            askNotifications.launch(Manifest.permission.POST_NOTIFICATIONS)
        }''', '''        if (ContextCompat.checkSelfPermission(this, audioPermission) != PackageManager.PERMISSION_GRANTED) {
