package app.posdater.ui

import android.annotation.SuppressLint
import android.content.Intent
import android.graphics.Color as AColor
import android.net.Uri
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.KeyboardArrowDown
import androidx.compose.material.icons.filled.KeyboardArrowUp
import androidx.compose.material.icons.filled.Share
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import app.posdater.data.PostRow
import coil.compose.AsyncImage

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ReaderScreen(p: PostRow, vm: MainViewModel, snackbar: SnackbarHostState) {
    val context = LocalContext.current
    fun open(url: String) = runCatching {
        context.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
    }
    val scroll = key(p.id) { rememberScrollState() }
    LaunchedEffect(p.id) { scroll.scrollTo(0) }

    Scaffold(
        snackbarHost = { SnackbarHost(snackbar) },
        topBar = { Column {
            TopAppBar(
                title = {},
                navigationIcon = { IconButton(onClick = vm::closeReader) { Icon(Icons.AutoMirrored.Filled.ArrowBack, "Back") } },
                actions = {
                    IconButton(onClick = { vm.step(-1) }) { Icon(Icons.Filled.KeyboardArrowUp, "Previous") }
                    IconButton(onClick = { vm.step(1) }) { Icon(Icons.Filled.KeyboardArrowDown, "Next") }
                    IconButton(onClick = { vm.toggleStar(p) }) {
                        Text(if (p.starred) "★" else "☆", fontSize = 22.sp,
                            color = if (p.starred) StarColor else MaterialTheme.colorScheme.onSurface)
                    }
                    IconButton(onClick = { vm.setRead(p, !p.read) }) {
                        Text(if (p.read) "●" else "○", fontSize = 18.sp)
                    }
                    IconButton(onClick = {
                        context.startActivity(Intent.createChooser(
                            Intent(Intent.ACTION_SEND).setType("text/plain").putExtra(Intent.EXTRA_TEXT, "${p.title}\n${p.url}"),
                            null).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
                    }) { Icon(Icons.Filled.Share, "Share") }
                },
            )
            // How far through the post you are.
            androidx.compose.material3.LinearProgressIndicator(
                progress = { if (scroll.maxValue > 0) scroll.value.toFloat() / scroll.maxValue else 0f },
                modifier = Modifier.fillMaxWidth().height(3.dp),
            )
        } },
    ) { padding ->
        Column(
            Modifier.fillMaxSize().padding(padding).verticalScroll(scroll).padding(horizontal = 18.dp, vertical = 8.dp),
        ) {
            Text(
                listOfNotNull(p.sourceName.ifEmpty { null }, p.author, relativeTime(p.published), p.minutes?.let { "$it min read" })
                    .joinToString(" · "),
                style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            p.topic?.let {
                Text("#$it", color = colorFor(it), style = MaterialTheme.typography.labelLarge, fontWeight = FontWeight.Bold,
                    modifier = Modifier.padding(top = 8.dp))
            }
            Text(p.title, style = MaterialTheme.typography.headlineSmall, fontWeight = FontWeight.Bold,
                modifier = Modifier.padding(top = 6.dp, bottom = 14.dp))

            val content = p.content
            if (content != null) {
                key(p.id) { ArticleView(content, p.url) { open(it) } }
            } else {
                p.image?.let {
                    AsyncImage(model = it, contentDescription = null, contentScale = ContentScale.Crop,
                        modifier = Modifier.fillMaxWidth().heightIn(max = 260.dp).clip(RoundedCornerShape(10.dp)))
                    Spacer(Modifier.height(14.dp))
                }
                p.summary?.let { Text(it, style = MaterialTheme.typography.bodyLarge) }
            }
            if (content == null || (p.bodyChars ?: 0) < app.posdater.data.Html.TEASER_CHARS) {
                Card(
                    colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceVariant),
                    modifier = Modifier.fillMaxWidth().padding(top = 16.dp),
                ) {
                    Column(Modifier.padding(14.dp)) {
                        Text("This feed only carries ${if (p.summary != null || content != null) "a teaser" else "the title"}.",
                            style = MaterialTheme.typography.bodyMedium)
                        TextButton(onClick = { open(p.url) }) { Text("Read the full post ↗") }
                    }
                }
            }

            key(p.id) { NoteBox(p, vm) }

            HorizontalDivider(Modifier.padding(vertical = 18.dp))
            Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                OutlinedButton(onClick = { open(p.url) }) { Text("Open original ↗") }
                vm.neighbour(1)?.let { Button(onClick = { vm.step(1) }) { Text("Next post ↓") } }
            }
            vm.neighbour(1)?.let {
                Text(it.title, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.padding(top = 6.dp))
            }
            Spacer(Modifier.height(40.dp))
        }
    }
}

@Composable
private fun NoteBox(p: PostRow, vm: MainViewModel) {
    var text by remember { mutableStateOf(p.note ?: "") }
    var focused by remember { mutableStateOf(false) }
    Text("What did you take from it?", fontWeight = FontWeight.SemiBold, modifier = Modifier.padding(top = 24.dp, bottom = 6.dp))
    OutlinedTextField(
        value = text, onValueChange = { text = it.take(2000) },
        placeholder = { Text("One sentence is enough.") },
        modifier = Modifier.fillMaxWidth().onFocusChanged {
            if (focused && !it.isFocused) vm.saveNote(p, text)
            focused = it.isFocused
        },
        minLines = 2,
    )
    if (text.trim() != (p.note ?: "")) {
        TextButton(onClick = { vm.saveNote(p, text) }) { Text("Save note") }
    }
}

/** Sanitised feed HTML in a WebView with JavaScript off; links open in the browser. */
@SuppressLint("SetJavaScriptEnabled")
@Composable
private fun ArticleView(html: String, baseUrl: String, openLink: (String) -> Unit) {
    val cs = MaterialTheme.colorScheme
    fun hex(c: Color) = String.format("#%06X", 0xFFFFFF and c.toArgb())
    val page = """<!doctype html><html><head><meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <style>
          body{margin:0;padding:0;font:17px/1.7 sans-serif;color:${hex(cs.onSurface)};background:transparent;overflow-wrap:anywhere}
          p,li,h1,h2,h3,h4,h5,h6,blockquote,figcaption,td,th,pre{unicode-bidi:plaintext;text-align:start}
          img{max-width:100%;height:auto;border-radius:8px;display:block;margin:14px auto}
          a{color:${hex(cs.primary)}}
          pre{background:${hex(cs.surfaceVariant)};padding:12px;border-radius:8px;overflow-x:auto;font-size:14px;line-height:1.5;direction:ltr;text-align:left}
          code{font-family:monospace;font-size:.92em}
          blockquote{margin:16px 0;padding:2px 14px;border-inline-start:3px solid ${hex(cs.primary)};color:${hex(cs.onSurfaceVariant)}}
          table{border-collapse:collapse;display:block;overflow-x:auto}
          td,th{border:1px solid ${hex(cs.outlineVariant)};padding:4px 8px}
          figure{margin:16px 0} figcaption{text-align:center;color:${hex(cs.onSurfaceVariant)};font-size:14px}
          hr{border:none;border-top:1px solid ${hex(cs.outlineVariant)}}
          h1,h2,h3{line-height:1.3}
        </style></head><body dir="auto">$html</body></html>"""
    AndroidView(
        modifier = Modifier.fillMaxWidth(),
        factory = { ctx ->
            WebView(ctx).apply {
                settings.javaScriptEnabled = false
                settings.allowFileAccess = false
                settings.allowContentAccess = false
                settings.domStorageEnabled = false
                isVerticalScrollBarEnabled = false
                setBackgroundColor(AColor.TRANSPARENT)
                webViewClient = object : WebViewClient() {
                    override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                        openLink(request.url.toString())
                        return true
                    }
                }
                loadDataWithBaseURL(baseUrl, page, "text/html", "utf-8", null)
            }
        },
    )
}
