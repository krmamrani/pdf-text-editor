package com.pdftexteditor.app

import android.annotation.SuppressLint
import android.content.Context
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.Path
import android.graphics.RectF
import android.util.AttributeSet
import android.util.LruCache
import android.view.GestureDetector
import android.view.MotionEvent
import android.view.View
import android.view.ViewGroup
import androidx.recyclerview.widget.RecyclerView
import com.artifex.mupdf.fitz.Point
import com.artifex.mupdf.fitz.Rect
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/** One page: the rendered bitmap plus search and selection marks drawn on top. */
class PageView(context: Context) : View(context) {
    var pageIndex = -1
    var pageRect: Rect = Rect(0f, 0f, 612f, 792f)
    var bitmap: Bitmap? = null
        set(v) { field = v; invalidate() }
    var hits: List<Rect> = emptyList()
        set(v) { field = v; invalidate() }
    var current: List<Rect> = emptyList()
        set(v) { field = v; invalidate() }
    var onTap: ((page: Int, x: Float, y: Float) -> Unit)? = null

    private val hitPaint = Paint().apply { color = Color.argb(90, 255, 200, 0) }
    private val curPaint = Paint().apply { color = Color.argb(110, 255, 120, 0) }
    private val blank = Paint().apply { color = Color.WHITE }
    private val dst = RectF()

    private val gestures = GestureDetector(context, object : GestureDetector.SimpleOnGestureListener() {
        override fun onDown(e: MotionEvent) = true
        override fun onSingleTapUp(e: MotionEvent): Boolean {
            val s = scale()
            if (s <= 0f) return false
            onTap?.invoke(pageIndex, e.x / s + pageRect.x0, e.y / s + pageRect.y0)
            return true
        }
    })

    fun scale(): Float = if (width > 0) width / (pageRect.x1 - pageRect.x0) else 0f

    override fun onMeasure(widthMeasureSpec: Int, heightMeasureSpec: Int) {
        val w = MeasureSpec.getSize(widthMeasureSpec)
        val h = (w * (pageRect.y1 - pageRect.y0) / (pageRect.x1 - pageRect.x0)).toInt()
        setMeasuredDimension(w, h)
    }

    override fun onDraw(canvas: Canvas) {
        val b = bitmap
        dst.set(0f, 0f, width.toFloat(), height.toFloat())
        if (b != null) canvas.drawBitmap(b, null, dst, null) else canvas.drawRect(dst, blank)
        val s = scale()
        for (r in hits) canvas.drawRect(toView(r, s), hitPaint)
        for (r in current) canvas.drawRect(toView(r, s), curPaint)
    }

    private fun toView(r: Rect, s: Float) =
        RectF((r.x0 - pageRect.x0) * s, (r.y0 - pageRect.y0) * s, (r.x1 - pageRect.x0) * s, (r.y1 - pageRect.y0) * s)

    @SuppressLint("ClickableViewAccessibility")
    override fun onTouchEvent(event: MotionEvent): Boolean = gestures.onTouchEvent(event)
}

class PageAdapter(
    private val engine: PdfEngine,
    private val scope: CoroutineScope,
    private val onTap: (page: Int, x: Float, y: Float) -> Unit,
) : RecyclerView.Adapter<PageAdapter.Holder>() {

    class Holder(val view: PageView) : RecyclerView.ViewHolder(view) {
        var job: Job? = null
    }

    var pageWidthPx = 1080
    var hits: List<PdfEngine.Hit> = emptyList()
    var currentHit = -1
    private var bounds: List<Rect> = emptyList()
    private val cache = object : LruCache<String, Bitmap>((Runtime.getRuntime().maxMemory() / 5).toInt()) {
        override fun sizeOf(key: String, value: Bitmap) = value.byteCount
    }

    @SuppressLint("NotifyDataSetChanged")
    fun reload(newBounds: List<Rect>) {
        bounds = newBounds
        cache.evictAll()
        notifyDataSetChanged()
    }

    fun pageChanged(index: Int) {
        val prefix = "$index@"
        cache.snapshot().keys.filter { it.startsWith(prefix) }.forEach { cache.remove(it) }
        notifyItemChanged(index)
    }

    @SuppressLint("NotifyDataSetChanged")
    fun allChanged() {
        cache.evictAll()
        notifyDataSetChanged()
    }

    override fun getItemCount() = bounds.size

    override fun onCreateViewHolder(parent: ViewGroup, viewType: Int): Holder {
        val v = PageView(parent.context)
        val dp = parent.resources.displayMetrics.density
        v.layoutParams = RecyclerView.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT)
            .apply { setMargins(0, (8 * dp).toInt(), 0, (8 * dp).toInt()) }
        // A soft shadow so white pages stand out from the light background.
        v.outlineProvider = android.view.ViewOutlineProvider.BOUNDS
        v.elevation = 2 * dp
        v.onTap = onTap
        return Holder(v)
    }

    override fun onBindViewHolder(holder: Holder, position: Int) {
        val v = holder.view
        holder.job?.cancel()
        v.pageIndex = position
        v.pageRect = bounds[position]
        v.contentDescription = v.context.getString(R.string.page_n, position + 1)
        v.hits = hits.filter { it.page == position }.flatMap { it.rects }
        v.current = hits.getOrNull(currentHit)?.takeIf { it.page == position }?.rects ?: emptyList()
        v.requestLayout()
        val width = pageWidthPx
        val key = "$position@$width"
        val cached = cache.get(key)
        v.bitmap = cached
        if (cached != null) return
        holder.job = scope.launch {
            val bmp = try {
                withContext(engine.dispatcher) { if (engine.isOpen) engine.render(position, width) else null }
            } catch (e: RuntimeException) {
                null
            }
            if (bmp != null && v.pageIndex == position) {
                cache.put(key, bmp)
                v.bitmap = bmp
            }
        }
    }

    override fun onViewRecycled(holder: Holder) {
        holder.job?.cancel()
        holder.view.bitmap = null
    }
}

/** A finger signature pad. Strokes are kept in view pixels. */
class SignatureView @JvmOverloads constructor(context: Context, attrs: AttributeSet? = null) : View(context, attrs) {
    val strokes = ArrayList<ArrayList<android.graphics.PointF>>()
    private val paint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.rgb(20, 30, 120)
        style = Paint.Style.STROKE
        strokeWidth = 5f * resources.displayMetrics.density / 2f
        strokeCap = Paint.Cap.ROUND
        strokeJoin = Paint.Join.ROUND
    }
    private val line = Paint().apply { color = Color.LTGRAY; strokeWidth = 2f }

    fun clear() {
        strokes.clear()
        invalidate()
    }

    override fun onDraw(canvas: Canvas) {
        canvas.drawColor(Color.WHITE)
        val y = height * 0.75f
        canvas.drawLine(width * 0.08f, y, width * 0.92f, y, line)
        for (s in strokes) {
            if (s.size == 1) { canvas.drawPoint(s[0].x, s[0].y, paint); continue }
            val p = Path()
            s.forEachIndexed { i, pt -> if (i == 0) p.moveTo(pt.x, pt.y) else p.lineTo(pt.x, pt.y) }
            canvas.drawPath(p, paint)
        }
    }

    @SuppressLint("ClickableViewAccessibility")
    override fun onTouchEvent(e: MotionEvent): Boolean {
        parent?.requestDisallowInterceptTouchEvent(true)
        when (e.actionMasked) {
            MotionEvent.ACTION_DOWN -> strokes.add(arrayListOf(android.graphics.PointF(e.x, e.y)))
            // ACTION_UP carries the last point of the stroke (and, on a busy phone, batched
            // history); without it the end of a fast stroke is lost.
            MotionEvent.ACTION_MOVE, MotionEvent.ACTION_UP -> {
                val s = strokes.lastOrNull() ?: return true
                for (h in 0 until e.historySize) s.add(android.graphics.PointF(e.getHistoricalX(h), e.getHistoricalY(h)))
                s.add(android.graphics.PointF(e.x, e.y))
            }
        }
        invalidate()
        return true
    }

    /**
     * The drawing scaled to [widthPt] points wide, centred on (cx, cy) in page coordinates.
     */
    fun toPage(cx: Float, cy: Float, widthPt: Float): List<List<Point>> {
        val all = strokes.flatten()
        if (all.isEmpty()) return emptyList()
        val minX = all.minOf { it.x }; val maxX = all.maxOf { it.x }
        val minY = all.minOf { it.y }; val maxY = all.maxOf { it.y }
        val w = maxOf(maxX - minX, 1f)
        val h = maxOf(maxY - minY, 1f)
        val s = widthPt / w
        return strokes.map { st ->
            st.map { Point(cx + (it.x - minX - w / 2) * s, cy + (it.y - minY - h / 2) * s) }
        }
    }
}
