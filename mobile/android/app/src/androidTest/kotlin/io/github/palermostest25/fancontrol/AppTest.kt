package io.github.palermostest25.fancontrol

import android.graphics.Bitmap
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.test.SemanticsNodeInteraction
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performTextReplacement
import androidx.compose.ui.test.performTouchInput
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File

/** The whole app against the demo server of mobile/fixtures.py on the computer the emulator runs on. */
@RunWith(AndroidJUnit4::class)
class AppTest {
    @get:Rule val rule = createAndroidComposeRule<MainActivity>()

    private fun shot(name: String) {
        rule.waitForIdle()
        val i = InstrumentationRegistry.getInstrumentation()
        val f = File(i.targetContext.getExternalFilesDir(null), "$name.png")
        f.outputStream().use { i.uiAutomation.takeScreenshot().compress(Bitmap.CompressFormat.PNG, 100, it) }
    }

    private fun waitFor(text: String, part: Boolean = false, seconds: Long = 20) =
        rule.waitUntil(seconds * 1000) { rule.onAllNodesWithText(text, substring = part).fetchSemanticsNodes().isNotEmpty() }

    private fun tap(text: String): SemanticsNodeInteraction = rule.onNodeWithText(text).performScrollTo().performClick()

    private fun write(field: String, text: String) = rule.onNode(hasText(field) and hasSetTextAction()).performTextReplacement(text)

    @Test fun everything() {
        write("Address", "10.0.2.2:18443")
        write("Password", "wrong-password")
        rule.onNodeWithText("Sign in").performClick()
        waitFor("Is this your Fan Control?")
        shot("1-trust")
        rule.onNodeWithText("Trust and sign in").performClick()
        waitFor("Wrong password")
        write("Password", "fan-control-demo")
        shot("2-sign-in")
        rule.onNodeWithText("Sign in").performClick()
        waitFor("Rack 1U")
        rule.onNodeWithText("Tower").assertExists()
        Thread.sleep(1500)
        shot("3-overview")

        rule.onNodeWithText("Rack 1U").performClick()
        waitFor("Right now")
        Thread.sleep(1500)
        shot("4-server")
        tap("Hold a temperature")
        tap("1 h")
        waitFor("Aim for", part = true)
        shot("5-hold")
        tap("Apply")
        waitFor("Keep under", part = true)
        tap("Cancel")
        rule.waitUntil(20_000) { rule.onAllNodesWithText("+30 min").fetchSemanticsNodes().isEmpty() }

        // drag the second point of the curve up, save, and see that the server kept it
        rule.onNodeWithTag("curve").performScrollTo()
        val top = rule.onNodeWithTag("curve").fetchSemanticsNode().positionInRoot.y
        rule.onNodeWithTag("curve").performTouchInput {
            val d = rule.density.density
            val x = 38 * d + (50f - 15) / 85 * (width - 50 * d)
            fun y(v: Int) = height - 24 * d - v / 100f * (height - 36 * d)
            down(Offset(x, y(30)))
            moveTo(Offset(x, y(34)))
            moveTo(Offset(x, y(38)))
            up()
        }
        waitFor("now at least", part = true)
        shot("6-curve")
        assertEquals("the graph moved under the finger", top, rule.onNodeWithTag("curve").fetchSemanticsNode().positionInRoot.y, 1f)
        rule.onNodeWithContentDescription("50 degrees, 38 percent", substring = true).assertExists()
        tap("Save")
        rule.waitUntil(20_000) { rule.onAllNodesWithText("Discard").fetchSemanticsNodes().isEmpty() }
        rule.onNodeWithContentDescription("50 degrees, 38 percent", substring = true).assertExists()
        rule.onNodeWithText("Mode").performScrollTo()
        shot("7-rest")

        rule.onNodeWithText("‹ All").performClick()
        waitFor("Tower")
        rule.onNodeWithText("Tower").performClick()
        waitFor("Open the web page")
        Thread.sleep(1500)
        shot("8-tower")
        rule.onNodeWithText("‹ All").performClick()
        rule.onNodeWithText("Account").performClick()
        rule.onNodeWithText("Sign out").performClick()
        waitFor("Sign in")
    }
}
