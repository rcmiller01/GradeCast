package com.comicgrader.app.collection

/**
 * How the Collection list is ordered (the Sort section of its overflow menu).
 * Value and Character exist only for the synced collection ([SYNCED_OPTIONS]): the old local list has
 * no price or character, and an option that cannot be honoured would only mislead ([LOCAL_OPTIONS]).
 */
enum class CollectionSort(val label: String) {
    NEWEST("Newest first"),
    OLDEST("Oldest first"),
    GRADE_HIGH("Grade, high to low"),
    GRADE_LOW("Grade, low to high"),
    NAME_AZ("Name, A to Z"),
    NAME_ZA("Name, Z to A"),
    VALUE_HIGH("Value, high to low"),
    VALUE_LOW("Value, low to high"),
    CHARACTER_AZ("Character, A to Z"),
    ;

    companion object {
        val DEFAULT = NEWEST

        /** What the old local list can honour. */
        val LOCAL_OPTIONS: List<CollectionSort> = listOf(NEWEST, OLDEST, GRADE_HIGH, GRADE_LOW, NAME_AZ, NAME_ZA)

        /** Everything the synced collection can honour. */
        val SYNCED_OPTIONS: List<CollectionSort> = values().toList()

        /** Unknown or missing saved values fall back to the default rather than failing. */
        fun parse(value: String?): CollectionSort = values().firstOrNull { it.name == value } ?: DEFAULT
    }
}

/** Orders items for display. Stable: ties keep a deterministic order by id, so rows never jump around. */
fun List<CollectionItem>.sortedFor(sort: CollectionSort): List<CollectionItem> {
    val byId = compareBy<CollectionItem> { it.id }
    return when (sort) {
        CollectionSort.NEWEST -> sortedWith(compareByDescending<CollectionItem> { it.acceptedAtEpochMs }.then(byId))
        CollectionSort.OLDEST -> sortedWith(compareBy<CollectionItem> { it.acceptedAtEpochMs }.then(byId))
        // A grade that is not a number goes last in both directions, never first.
        CollectionSort.GRADE_HIGH -> sortedWith(
            compareBy<CollectionItem> { it.gradeStr.toDoubleOrNull() == null }
                .thenByDescending { it.gradeStr.toDoubleOrNull() ?: 0.0 }.then(byId),
        )
        CollectionSort.GRADE_LOW -> sortedWith(
            compareBy<CollectionItem> { it.gradeStr.toDoubleOrNull() == null }
                .thenBy { it.gradeStr.toDoubleOrNull() ?: 0.0 }.then(byId),
        )
        CollectionSort.NAME_AZ -> sortedWith(Comparator<CollectionItem> { a, b -> naturalCompare(a.displayName, b.displayName) }.then(byId))
        CollectionSort.NAME_ZA -> sortedWith(Comparator<CollectionItem> { a, b -> naturalCompare(b.displayName, a.displayName) }.then(byId))
        // Unknown value / character goes last in both directions, never first.
        CollectionSort.VALUE_HIGH -> sortedWith(compareBy<CollectionItem> { it.fmvValue == null }.thenByDescending { it.fmvValue ?: 0.0 }.then(byId))
        CollectionSort.VALUE_LOW -> sortedWith(compareBy<CollectionItem> { it.fmvValue == null }.thenBy { it.fmvValue ?: 0.0 }.then(byId))
        CollectionSort.CHARACTER_AZ -> sortedWith(
            compareBy<CollectionItem> { it.primaryCharacter.isNullOrBlank() }
                .thenBy(String.CASE_INSENSITIVE_ORDER) { it.primaryCharacter.orEmpty() }.then(byId),
        )
    }
}

/** Case-insensitive, with runs of digits compared as numbers, so "Hulk #2" sorts before "Hulk #10". */
internal fun naturalCompare(a: String, b: String): Int {
    val x = a.lowercase()
    val y = b.lowercase()
    var i = 0
    var j = 0
    while (i < x.length && j < y.length) {
        if (x[i].isDigit() && y[j].isDigit()) {
            var ie = i
            while (ie < x.length && x[ie].isDigit()) ie++
            var je = j
            while (je < y.length && y[je].isDigit()) je++
            val na = x.substring(i, ie).trimStart('0')
            val nb = y.substring(j, je).trimStart('0')
            if (na.length != nb.length) return na.length - nb.length
            val c = na.compareTo(nb)
            if (c != 0) return c
            i = ie
            j = je
        } else {
            if (x[i] != y[j]) return x[i].compareTo(y[j])
            i++
            j++
        }
    }
    return (x.length - i) - (y.length - j)
}
