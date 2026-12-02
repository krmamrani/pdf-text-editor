package com.pdftexteditor.app

import android.annotation.SuppressLint
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.OpenableColumns
import android.text.InputType
import android.view.LayoutInflater
import android.view.Menu
import android.view.MenuItem
import android.view.View
import android.view.inputmethod.EditorInfo
import android.widget.EditText
import android.widget.HorizontalScrollView
import android.widget.TextView
import android.widget.Toast
import androidx.activity.addCallback
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.appcompat.widget.SearchView
import androidx.core.content.FileProvider
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat
import androidx.lifecycle.lifecycleScope
import androidx.recyclerview.widget.LinearLayoutManager
import androidx.recyclerview.widget.RecyclerView
import com.google.android.material.appbar.MaterialToolbar
import com.google.android.material.bottomnavigation.BottomNavigationView
import com.google.android.material.dialog.MaterialAlertDialogBuilder
import com.google.android.material.progressindicator.LinearProgressIndicator
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.File
import java.util.Locale

/** Keeps the open document across screen rotation and theme changes. */
object Session {
    private var engine: PdfEngine? = null
    var name: String = ""
    var savedSinceEdit = true

    fun engine(context: Context): PdfEngine = engine ?: PdfEngine(workDir(context)).also { engine = it }

    fun workDir(context: Context) = File(context.cacheDir, "work").apply { mkdirs() }
}

class MainActivity : AppCompatActivity() {

    private enum class Mode { VIEW, EDIT, ADD, SIGN }

    private lateinit var engine: PdfEngine
    private lateinit var adapter: PageAdapter
    private lateinit var recycler: RecyclerView
    private lateinit var hscroll: HorizontalScrollView
    private lateinit var empty: View
    private lateinit var hint: TextView
    private lateinit var progress: LinearProgressIndicator
    private lateinit var modes: BottomNavigationView
    private lateinit var content: View
    private var bottomInset = 0

    private var mode = Mode.VIEW
    private var signature: SignatureView? = null
    private var zoom = 1f
    private var canUndo = false
    private var canRedo = false
    private var busy = 0
    private var lastQuery = ""

    private val openLauncher = registerForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        if (uri != null) confirmDiscard { openUri(uri) }
    }
    private val saveLauncher = registerForActivityResult(ActivityResultContracts.CreateDocument("application/pdf")) { uri ->
        if (uri != null) saveTo(uri)
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        enableEdgeToEdge()
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)
        val root = findViewById<View>(R.id.root)
        ViewCompat.setOnApplyWindowInsetsListener(root) { v, insets ->
            val bars = insets.getInsets(WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.displayCutout())
            val ime = insets.getInsets(WindowInsetsCompat.Type.ime()).bottom
            // Without the keyboard, the bottom inset goes to whichever view is at the bottom,
            // so the mode bar's colour reaches behind the gesture bar.
            v.setPadding(bars.left, bars.top, bars.right, ime)
            bottomInset = if (ime > 0) 0 else bars.bottom
            applyBottomInset()
            WindowInsetsCompat.CONSUMED
        }
        setSupportActionBar(findViewById<MaterialToolbar>(R.id.toolbar))

        engine = Session.engine(this)
        recycler = findViewById(R.id.pages)
        hscroll = findViewById(R.id.hscroll)
        empty = findViewById(R.id.empty)
        hint = findViewById(R.id.hint)
        progress = findViewById(R.id.progress)
        modes = findViewById(R.id.modes)
        content = findViewById(R.id.content)

        adapter = PageAdapter(engine, lifecycleScope, ::onPageTap)
        recycler.layoutManager = LinearLayoutManager(this)
        recycler.adapter = adapter
        recycler.setItemViewCacheSize(2)
        hscroll.addOnLayoutChangeListener { _, l, _, r, _, ol, _, or_, _ -> if (r - l != or_ - ol) applyWidth() }

        findViewById<View>(R.id.open_button).setOnClickListener { openLauncher.launch(arrayOf("application/pdf")) }
        // After rotation the bar starts again on View, like the mode itself.
        modes.isSaveEnabled = false
        modes.setOnItemSelectedListener { item ->
            mode = when (item.itemId) {
                R.id.mode_edit -> Mode.EDIT
                R.id.mode_add -> Mode.ADD
                R.id.mode_sign -> Mode.SIGN
                else -> Mode.VIEW
            }
            if (mode == Mode.SIGN) drawSignature() else signature = null
            updateHint()
            true
        }
        modes.setOnItemReselectedListener { item ->
            // Tapping Sign again redraws the signature.
            if (item.itemId == R.id.mode_sign) drawSignature()
        }

        onBackPressedDispatcher.addCallback(this) {
            confirmDiscard {
                isEnabled = false
                onBackPressedDispatcher.onBackPressed()
            }
        }

        if (engine.isOpen) showDocument() else handleIntent(intent)
        updateHint()
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handleIntent(intent)
    }

    override fun onDestroy() {
        super.onDestroy()
        if (isFinishing && !isChangingConfigurations) {
            CoroutineScope(engine.dispatcher).launch { engine.close() }
            Session.name = ""
            Session.savedSinceEdit = true
        }
    }

    @Suppress("DEPRECATION")
    private fun handleIntent(intent: Intent?) {
        val uri: Uri? = when (intent?.action) {
            Intent.ACTION_VIEW -> intent.data
            Intent.ACTION_SEND ->
                if (Build.VERSION.SDK_INT >= 33) intent.getParcelableExtra(Intent.EXTRA_STREAM, Uri::class.java)
                else intent.getParcelableExtra(Intent.EXTRA_STREAM)
            else -> null
        }
        if (uri != null) {
            setIntent(Intent())
            confirmDiscard { openUri(uri) }
        }
    }

    // ---- opening ---------------------------------------------------------------------------

    private fun displayName(uri: Uri): String {
        try {
            contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
                if (c.moveToFirst()) c.getString(0)?.let { return it }
            }
        } catch (_: Exception) {
        }
        return uri.lastPathSegment?.substringAfterLast('/') ?: "document.pdf"
    }

    private fun openUri(uri: Uri) {
        busy(true)
        lifecycleScope.launch {
            try {
                withContext(engine.dispatcher) { engine.close() }
                adapter.reload(emptyList())
                val name = withContext(Dispatchers.IO) { displayName(uri) }
                val file = File(Session.workDir(this@MainActivity), "open.pdf")
                withContext(Dispatchers.IO) {
                    // The original is only read; all work happens on this private copy.
                    val input = contentResolver.openInputStream(uri) ?: throw java.io.IOException("no input")
                    input.use { i -> file.outputStream().use { o -> i.copyTo(o) } }
                }
                val r = withContext(engine.dispatcher) { engine.open(file) }
                Session.name = name
                Session.savedSinceEdit = true
                when (r) {
                    PdfEngine.OpenResult.OK -> showDocument()
                    PdfEngine.OpenResult.NEEDS_PASSWORD -> askPassword(false)
                    PdfEngine.OpenResult.NOT_PDF -> message(getString(R.string.not_pdf))
                }
            } catch (e: Exception) {
                showEmpty()
                message(getString(R.string.open_failed, e.message ?: e.javaClass.simpleName))
            } finally {
                busy(false)
            }
        }
    }

    private fun askPassword(wrong: Boolean) {
        val field = EditText(this).apply {
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
            hint = getString(R.string.password_hint)
        }
        MaterialAlertDialogBuilder(this)
            .setTitle(R.string.password_title)
            .setMessage(if (wrong) R.string.password_wrong else R.string.password_message)
            .setView(padded(field))
            .setPositiveButton(R.string.ok) { _, _ ->
                val pw = field.text.toString()
                lifecycleScope.launch {
                    val ok = withContext(engine.dispatcher) { engine.authenticate(pw) }
                    if (ok) showDocument() else askPassword(true)
                }
            }
            .setNegativeButton(R.string.cancel) { _, _ ->
                lifecycleScope.launch { withContext(engine.dispatcher) { engine.close() }; showEmpty() }
            }
            .setCancelable(false)
            .show()
    }

    private fun showDocument() {
        empty.visibility = View.GONE
        hscroll.visibility = View.VISIBLE
        supportActionBar?.title = Session.name.ifEmpty { getString(R.string.app_name) }
        val n = engine.pageBounds.size
        supportActionBar?.subtitle = resources.getQuantityString(R.plurals.pages, n, n)
        adapter.hits = emptyList()
        adapter.currentHit = -1
        adapter.reload(engine.pageBounds)
        applyWidth()
        refreshState()
    }

    private fun showEmpty() {
        empty.visibility = View.VISIBLE
        hscroll.visibility = View.GONE
        supportActionBar?.title = getString(R.string.app_name)
        supportActionBar?.subtitle = null
        adapter.reload(emptyList())
        invalidateOptionsMenu()
    }

    private fun applyWidth() {
        hscroll.post {
            val viewport = hscroll.width
            if (viewport <= 0) return@post
            val w = (viewport * zoom).toInt()
            val lp = recycler.layoutParams
            if (lp.width != w) {
                lp.width = w
                recycler.layoutParams = lp
            }
            if (adapter.pageWidthPx != w) {
                adapter.pageWidthPx = w
                adapter.allChanged()
            }
        }
    }

    // ---- editing ---------------------------------------------------------------------------

    private fun updateHint() {
        hint.setText(
            when (mode) {
                Mode.VIEW -> R.string.hint_view
                Mode.EDIT -> R.string.hint_edit
                Mode.ADD -> R.string.hint_add
                Mode.SIGN -> if (signature == null) R.string.hint_sign else R.string.hint_place_sign
            }
        )
    }

    private fun onPageTap(page: Int, x: Float, y: Float) {
        if (busy > 0 || !engine.isOpen) return
        when (mode) {
            Mode.VIEW -> Unit
            Mode.EDIT -> lifecycleScope.launch {
                val line = withContext(engine.dispatcher) { engine.lineAt(page, x, y) }
                if (line == null) toast(R.string.no_line) else editLineDialog(page, line)
            }
            Mode.ADD -> addTextDialog(page, x, y)
            Mode.SIGN -> {
                val sig = signature
                if (sig == null) drawSignature() else {
                    val strokes = sig.toPage(x, y, SIGNATURE_WIDTH_PT)
                    signature = null
                    modes.selectedItemId = R.id.mode_view
                    runEdit(page) { engine.addSignature(page, strokes, floatArrayOf(0.08f, 0.12f, 0.47f), 1.4f) }
                }
            }
        }
    }

    private fun textDialog(title: Int, text: String, size: Float, onOk: (String, Float) -> Unit) {
        val v = LayoutInflater.from(this).inflate(R.layout.dialog_text, null)
        val textField = v.findViewById<EditText>(R.id.text)
        val sizeField = v.findViewById<EditText>(R.id.size)
        textField.setText(text)
        textField.setSelection(text.length)
        sizeField.setText(String.format(Locale.US, "%.1f", size).removeSuffix(".0"))
        textField.imeOptions = EditorInfo.IME_ACTION_DONE
        MaterialAlertDialogBuilder(this)
            .setTitle(title)
            .setView(v)
            .setPositiveButton(R.string.ok) { _, _ ->
                val s = sizeField.text.toString().replace(',', '.').toFloatOrNull()?.coerceIn(2f, 200f) ?: size
                onOk(textField.text.toString().replace('\n', ' '), s)
            }
            .setNegativeButton(R.string.cancel, null)
            .show()
        textField.requestFocus()
    }

    private fun editLineDialog(page: Int, line: TextLine) {
        textDialog(R.string.edit_line_title, line.text, line.size) { newText, size ->
            if (newText == line.text && size == line.size) return@textDialog
            runEdit(page) { engine.replaceLine(page, line, newText, size) }
        }
    }

    private fun addTextDialog(page: Int, x: Float, y: Float) {
        textDialog(R.string.add_text_title, "", 12f) { text, size ->
            if (text.isBlank()) return@textDialog
            runEdit(page) { engine.addText(page, x, y, text, size, 0xFF000000.toInt()) }
        }
    }

    private fun drawSignature() {
        val pad = SignatureView(this)
        val h = (resources.displayMetrics.density * 200).toInt()
        pad.layoutParams = android.view.ViewGroup.LayoutParams(android.view.ViewGroup.LayoutParams.MATCH_PARENT, h)
        val box = android.widget.FrameLayout(this).apply {
            val p = (resources.displayMetrics.density * 16).toInt()
            setPadding(p, p, p, 0)
            addView(pad, android.widget.FrameLayout.LayoutParams(android.widget.FrameLayout.LayoutParams.MATCH_PARENT, h))
        }
        val dlg = MaterialAlertDialogBuilder(this)
            .setTitle(R.string.hint_sign)
            .setView(box)
            .setPositiveButton(R.string.ok) { _, _ ->
                if (pad.strokes.isEmpty()) modes.selectedItemId = R.id.mode_view else signature = pad
                updateHint()
            }
            .setNeutralButton(R.string.clear, null)
            .setNegativeButton(R.string.cancel) { _, _ -> modes.selectedItemId = R.id.mode_view }
            .setOnCancelListener { modes.selectedItemId = R.id.mode_view }
            .show()
        dlg.getButton(android.content.DialogInterface.BUTTON_NEUTRAL).setOnClickListener { pad.clear() }
    }

    private fun runEdit(page: Int, block: () -> Unit) {
        busy(true)
        lifecycleScope.launch {
            try {
                withContext(engine.dispatcher) { block() }
                Session.savedSinceEdit = false
                adapter.pageChanged(page)
            } catch (e: Exception) {
                message(getString(R.string.edit_failed, e.message ?: e.javaClass.simpleName))
            } finally {
                busy(false)
                refreshState()
            }
        }
    }

    private fun undoRedo(undo: Boolean) {
        busy(true)
        lifecycleScope.launch {
            try {
                withContext(engine.dispatcher) { if (undo) engine.undo() else engine.redo() }
                Session.savedSinceEdit = false
                adapter.allChanged()
            } catch (e: Exception) {
                message(getString(R.string.edit_failed, e.message ?: e.javaClass.simpleName))
            } finally {
                busy(false)
                refreshState()
            }
        }
    }

    private fun refreshState() {
        lifecycleScope.launch {
            val (u, r) = withContext(engine.dispatcher) { engine.canUndo to engine.canRedo }
            canUndo = u
            canRedo = r
            invalidateOptionsMenu()
        }
    }

    // ---- find ------------------------------------------------------------------------------

    private fun find(query: String) {
        if (!engine.isOpen || query.isBlank()) return
        if (query == lastQuery && adapter.hits.isNotEmpty()) {
            showHit((adapter.currentHit + 1) % adapter.hits.size)
            return
        }
        lastQuery = query
        busy(true)
        lifecycleScope.launch {
            try {
                val hits = withContext(engine.dispatcher) { engine.search(query) }
                adapter.hits = hits
                adapter.currentHit = -1
                if (hits.isEmpty()) {
                    adapter.allChanged()
                    toast(R.string.not_found)
                } else {
                    Toast.makeText(this@MainActivity, resources.getQuantityString(R.plurals.found, hits.size, hits.size), Toast.LENGTH_SHORT).show()
                    showHit(0)
                }
            } finally {
                busy(false)
            }
        }
    }

    private fun showHit(i: Int) {
        val hit = adapter.hits.getOrNull(i) ?: return
        adapter.currentHit = i
        adapter.allChanged()
        val b = engine.pageBounds.getOrNull(hit.page) ?: return
        val scale = adapter.pageWidthPx / (b.x1 - b.x0)
        val r = hit.rects.first()
        val offset = (recycler.height / 3 - (r.y0 - b.y0) * scale).toInt()
        (recycler.layoutManager as LinearLayoutManager).scrollToPositionWithOffset(hit.page, offset)
        hscroll.post { hscroll.smoothScrollTo(((r.x0 - b.x0) * scale - hscroll.width / 3).toInt().coerceAtLeast(0), 0) }
    }

    // ---- saving ----------------------------------------------------------------------------

    private fun suggestedName(): String {
        val base = Session.name.ifEmpty { "document.pdf" }.removeSuffix(".pdf").removeSuffix(".PDF")
        return "$base-edited.pdf"
    }

    private fun saveTo(uri: Uri) {
        busy(true)
        lifecycleScope.launch {
            try {
                val tmp = File(Session.workDir(this@MainActivity), "out.pdf")
                withContext(engine.dispatcher) { engine.saveCopy(tmp) }
                withContext(Dispatchers.IO) {
                    val out = contentResolver.openOutputStream(uri, "wt") ?: throw java.io.IOException("no output")
                    out.use { o -> tmp.inputStream().use { it.copyTo(o) } }
                    tmp.delete()
                }
                Session.savedSinceEdit = true
                toast(R.string.saved)
            } catch (e: Exception) {
                message(getString(R.string.save_failed, e.message ?: e.javaClass.simpleName))
            } finally {
                busy(false)
            }
        }
    }

    private fun share() {
        busy(true)
        lifecycleScope.launch {
            try {
                val dir = File(cacheDir, "shared").apply { mkdirs(); listFiles()?.forEach { it.delete() } }
                val file = File(dir, suggestedName().replace(Regex("[\\\\/:*?\"<>|]"), "_"))
                withContext(engine.dispatcher) { engine.saveCopy(file) }
                val uri = FileProvider.getUriForFile(this@MainActivity, "$packageName.files", file)
                val send = Intent(Intent.ACTION_SEND)
                    .setType("application/pdf")
                    .putExtra(Intent.EXTRA_STREAM, uri)
                    .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                startActivity(Intent.createChooser(send, getString(R.string.share)))
            } catch (e: Exception) {
                message(getString(R.string.save_failed, e.message ?: e.javaClass.simpleName))
            } finally {
                busy(false)
            }
        }
    }

    // ---- menu ------------------------------------------------------------------------------

    override fun onCreateOptionsMenu(menu: Menu): Boolean {
        menuInflater.inflate(R.menu.main, menu)
        val search = menu.findItem(R.id.action_find).actionView as SearchView
        search.queryHint = getString(R.string.find)
        search.setOnQueryTextListener(object : SearchView.OnQueryTextListener {
            override fun onQueryTextSubmit(query: String): Boolean {
                find(query)
                return true
            }

            override fun onQueryTextChange(newText: String) = false
        })
        return true
    }

    override fun onPrepareOptionsMenu(menu: Menu): Boolean {
        val open = engine.isOpen
        for (id in intArrayOf(R.id.action_find, R.id.action_save, R.id.action_share, R.id.action_zoom_in, R.id.action_zoom_out)) {
            menu.findItem(id)?.isVisible = open
        }
        menu.findItem(R.id.action_undo)?.apply { isVisible = open; isEnabled = canUndo; icon?.alpha = if (canUndo) 255 else 90 }
        menu.findItem(R.id.action_redo)?.apply { isVisible = open; isEnabled = canRedo; icon?.alpha = if (canRedo) 255 else 90 }
        modes.visibility = if (open) View.VISIBLE else View.GONE
        hint.visibility = if (open) View.VISIBLE else View.GONE
        applyBottomInset()
        return super.onPrepareOptionsMenu(menu)
    }

    private fun applyBottomInset() {
        if (!::modes.isInitialized) return
        val barShown = modes.visibility == View.VISIBLE
        modes.setPadding(0, 0, 0, if (barShown) bottomInset else 0)
        content.setPadding(0, 0, 0, if (barShown) 0 else bottomInset)
    }

    override fun onOptionsItemSelected(item: MenuItem): Boolean {
        if (busy > 0 && item.itemId != R.id.action_about) return true
        when (item.itemId) {
            R.id.action_open -> openLauncher.launch(arrayOf("application/pdf"))
            R.id.action_undo -> undoRedo(true)
            R.id.action_redo -> undoRedo(false)
            R.id.action_save -> saveLauncher.launch(suggestedName())
            R.id.action_share -> share()
            R.id.action_zoom_in -> { zoom = (zoom + 0.5f).coerceAtMost(2.5f); applyWidth() }
            R.id.action_zoom_out -> { zoom = (zoom - 0.5f).coerceAtLeast(1f); applyWidth() }
            R.id.action_about -> about()
            else -> return super.onOptionsItemSelected(item)
        }
        return true
    }

    private fun about() {
        MaterialAlertDialogBuilder(this)
            .setTitle(R.string.app_name)
            .setMessage(getString(R.string.about_text, BuildConfig.VERSION_NAME, getString(R.string.source_url)))
            .setPositiveButton(R.string.ok, null)
            .show()
    }

    // ---- helpers ---------------------------------------------------------------------------

    private fun confirmDiscard(then: () -> Unit) {
        if (!engine.isOpen || Session.savedSinceEdit || !canUndo) {
            then()
            return
        }
        MaterialAlertDialogBuilder(this)
            .setTitle(R.string.discard_title)
            .setMessage(R.string.discard_message)
            .setPositiveButton(R.string.discard) { _, _ -> then() }
            .setNegativeButton(R.string.cancel, null)
            .show()
    }

    @SuppressLint("NotifyDataSetChanged")
    private fun busy(on: Boolean) {
        busy += if (on) 1 else -1
        if (busy < 0) busy = 0
        progress.visibility = if (busy > 0) View.VISIBLE else View.INVISIBLE
    }

    private fun padded(v: View): View {
        val p = (resources.displayMetrics.density * 20).toInt()
        return android.widget.FrameLayout(this).apply { setPadding(p, p / 2, p, 0); addView(v) }
    }

    private fun toast(res: Int) = Toast.makeText(this, res, Toast.LENGTH_SHORT).show()

    private fun message(text: String) {
        MaterialAlertDialogBuilder(this).setMessage(text).setPositiveButton(R.string.ok, null).show()
    }

    companion object {
        private const val SIGNATURE_WIDTH_PT = 150f
    }
}
