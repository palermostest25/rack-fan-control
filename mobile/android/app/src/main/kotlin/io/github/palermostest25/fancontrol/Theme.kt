package io.github.palermostest25.fancontrol

import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Typography
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.ExperimentalTextApi
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.Font
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontVariation
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.sp

/** The same colours as the web page, for both themes. */
class Palette(val bg: Color, val surface: Color, val ink: Color, val ink2: Color, val ink3: Color, val rule: Color, val accent: Color, val onAccent: Color,
              val cool: Color, val ok: Color, val bad: Color) {
    fun of(t: Tone) = when (t) { Tone.OK -> ok; Tone.WARN -> accent; Tone.BAD -> bad; Tone.QUIET -> ink3 }
}

private val Light = Palette(Color(0xFFF2F0EB), Color(0xFFFAF9F6), Color(0xFF171717), Color(0xFF4F4D48), Color(0xFF6B6860), Color(0xFFDEDAD1),
    Color(0xFFC2410C), Color.White, Color(0xFF2C6B8A), Color(0xFF3B7A39), Color(0xFFC0301C))
private val Dark = Palette(Color(0xFF111110), Color(0xFF1B1B1A), Color(0xFFEBE9E4), Color(0xFFAAA79F), Color(0xFF8F8C84), Color(0xFF2C2B29),
    Color(0xFFFF6A33), Color(0xFF111110), Color(0xFF6EB0CF), Color(0xFF7FBF6A), Color(0xFFFF5A43))

val LocalPalette = staticCompositionLocalOf { Light }

@OptIn(ExperimentalTextApi::class)
private fun archivo(weight: Int, width: Float) = Font(R.font.archivo, FontWeight(weight),
    variationSettings = FontVariation.Settings(FontVariation.weight(weight), FontVariation.width(width)))

val Archivo = FontFamily(archivo(400, 100f), archivo(500, 100f), archivo(600, 100f), archivo(700, 100f))
val Narrow = FontFamily(archivo(450, 78f))

@Composable
fun FanControlTheme(content: @Composable () -> Unit) {
    val dark = isSystemInDarkTheme()
    val p = if (dark) Dark else Light
    val scheme = (if (dark) darkColorScheme() else lightColorScheme()).copy(
        primary = p.accent, onPrimary = p.onAccent, background = p.bg, onBackground = p.ink, surface = p.bg, onSurface = p.ink, onSurfaceVariant = p.ink2,
        surfaceContainer = p.surface, surfaceContainerHigh = p.surface, surfaceContainerHighest = p.surface, surfaceContainerLow = p.surface,
        secondaryContainer = p.accent, onSecondaryContainer = p.onAccent, outline = p.ink3, outlineVariant = p.rule, error = p.bad, tertiary = p.cool,
    )
    val base = Typography()
    fun TextStyle.f() = copy(fontFamily = Archivo, fontFeatureSettings = "tnum")
    val type = Typography(
        headlineMedium = base.headlineMedium.f().copy(fontWeight = FontWeight.SemiBold), headlineSmall = base.headlineSmall.f().copy(fontWeight = FontWeight.SemiBold),
        titleLarge = base.titleLarge.f().copy(fontWeight = FontWeight.SemiBold), titleMedium = base.titleMedium.f().copy(fontWeight = FontWeight.SemiBold, fontSize = 17.sp),
        titleSmall = base.titleSmall.f(), bodyLarge = base.bodyLarge.f(), bodyMedium = base.bodyMedium.f(), bodySmall = base.bodySmall.f().copy(fontSize = 13.sp),
        labelLarge = base.labelLarge.f().copy(fontWeight = FontWeight.SemiBold), labelMedium = base.labelMedium.f(), labelSmall = base.labelSmall.f(),
    )
    CompositionLocalProvider(LocalPalette provides p) { MaterialTheme(scheme, typography = type, content = content) }
}
