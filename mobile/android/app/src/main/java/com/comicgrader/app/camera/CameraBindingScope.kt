package com.comicgrader.app.camera

/** Main-thread ownership of one preview's use cases and its deferred bind callback. */
internal class CameraBindingScope {
    private var disposed = false
    private var release: (() -> Unit)? = null

    fun bind(onRelease: () -> Unit, bind: () -> Unit) {
        if (disposed) return
        check(release == null) { "preview already bound" }
        release = onRelease
        try {
            bind()
        } catch (error: Exception) {
            release = null
            onRelease()
            throw error
        }
    }

    fun dispose() {
        disposed = true
        val ownedRelease = release
        release = null
        ownedRelease?.invoke()
    }
}
