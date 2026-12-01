package app.posdater.ui

import android.os.Build
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.dynamicDarkColorScheme
import androidx.compose.material3.dynamicLightColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext

private val Light = lightColorScheme(
    primary = Color(0xFF2563EB), onPrimary = Color.White,
    primaryContainer = Color(0xFFE8EFFF), onPrimaryContainer = Color(0xFF1D4ED8),
    background = Color(0xFFF4F6F8), surface = Color(0xFFFFFFFF),
    surfaceVariant = Color(0xFFEEF1F4), outlineVariant = Color(0xFFE2E6EA),
)
private val Dark = darkColorScheme(
    primary = Color(0xFF5B9BFF), onPrimary = Color(0xFF0B1220),
    primaryContainer = Color(0xFF17233A), onPrimaryContainer = Color(0xFFBFD5FF),
    background = Color(0xFF101316), surface = Color(0xFF191D21),
    surfaceVariant = Color(0xFF22272C), outlineVariant = Color(0xFF282E34),
)

val StarColor = Color(0xFFF59E0B)
val OkColor = Color(0xFF16A34A)

@Composable
fun PosdaterTheme(theme: String, content: @Composable () -> Unit) {
    val dark = when (theme) { "light" -> false; "dark" -> true; else -> isSystemInDarkTheme() }
    val context = LocalContext.current
    val colors = when {
        Build.VERSION.SDK_INT >= 31 -> if (dark) dynamicDarkColorScheme(context) else dynamicLightColorScheme(context)
        dark -> Dark
        else -> Light
    }
    MaterialTheme(colorScheme = colors, content = content)
}
