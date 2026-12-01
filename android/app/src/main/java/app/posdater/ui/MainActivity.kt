package app.posdater.ui

import android.Manifest
import android.content.Intent
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.activity.viewModels
import androidx.compose.runtime.getValue
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.lifecycleScope
import kotlinx.coroutines.launch

class MainActivity : ComponentActivity() {
    companion object { const val EXTRA_TAB = "tab" }

    private val vm: MainViewModel by viewModels()

    private val notificationPermission = registerForActivityResult(ActivityResultContracts.RequestPermission()) {}

    private val exportLauncher = registerForActivityResult(ActivityResultContracts.CreateDocument("text/x-opml")) { uri ->
        if (uri == null) return@registerForActivityResult
        lifecycleScope.launch {
            val text = vm.exportOpml()
            runCatching { contentResolver.openOutputStream(uri)?.use { it.write(text.toByteArray()) } }
        }
    }

    private var importBackfill = false
    private val importLauncher = registerForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        if (uri == null) return@registerForActivityResult
        val text = runCatching {
            contentResolver.openInputStream(uri)?.use { it.readBytes().take(2 * 1024 * 1024 + 1).toByteArray().decodeToString() }
        }.getOrNull() ?: return@registerForActivityResult
        vm.importOpml(text, importBackfill)
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        enableEdgeToEdge()
        super.onCreate(savedInstanceState)
        handle(intent)
        if (Build.VERSION.SDK_INT >= 33) notificationPermission.launch(Manifest.permission.POST_NOTIFICATIONS)
        setContent {
            val st by vm.state.collectAsStateWithLifecycle()
            PosdaterTheme(st.appSettings.theme) {
                App(
                    vm = vm,
                    onExport = { exportLauncher.launch("posdater.opml") },
                    onImport = { backfill ->
                        importBackfill = backfill
                        importLauncher.launch(arrayOf("text/x-opml", "text/xml", "application/xml", "*/*"))
                    },
                )
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handle(intent)
    }

    override fun onResume() {
        super.onResume()
        vm.reload()
        vm.maybeSyncDesktop()
    }

    private fun handle(intent: Intent?) {
        intent ?: return
        if (intent.action == Intent.ACTION_SEND) {
            // Apps put the link in EXTRA_TEXT, often with other words around it.
            val text = intent.getStringExtra(Intent.EXTRA_TEXT).orEmpty()
            val url = Regex("https?://\\S+").find(text)?.value?.trimEnd(')', ']', '>', '"', '\'')
            vm.prefillFollow(url ?: text.trim().ifEmpty { null })
        }
        when (intent.getStringExtra(EXTRA_TAB)) {
            "today" -> vm.selectTab(Tab.TODAY)
            "unread" -> vm.selectTab(Tab.UNREAD)
        }
    }
}
