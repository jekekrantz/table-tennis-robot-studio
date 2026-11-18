package studio.tabletennis.robot;

import java.util.HashMap;
import java.util.Map;

/** Bounded exact timestamp join for Camera2 JPEG images and capture results. */
final class StillCapturePairer<I, R> {
    static final class Pair<I, R> {
        final long timestampNs;
        final I image;
        final R result;

        Pair(long timestampNs, I image, R result) {
            this.timestampNs = timestampNs;
            this.image = image;
            this.result = result;
        }
    }

    private final int maxPending;
    private final Map<Long, I> images = new HashMap<>();
    private final Map<Long, R> results = new HashMap<>();

    StillCapturePairer(int maxPending) {
        if (maxPending < 1) throw new IllegalArgumentException("maxPending must be positive");
        this.maxPending = maxPending;
    }

    Pair<I, R> addImage(long timestampNs, I image) {
        if (images.putIfAbsent(timestampNs, image) != null) throw new IllegalStateException("Duplicate image timestamp " + timestampNs);
        try { return takePair(timestampNs); }
        catch (RuntimeException error) { images.remove(timestampNs); throw error; }
    }

    Pair<I, R> addResult(long timestampNs, R result) {
        if (results.putIfAbsent(timestampNs, result) != null) throw new IllegalStateException("Duplicate result timestamp " + timestampNs);
        try { return takePair(timestampNs); }
        catch (RuntimeException error) { results.remove(timestampNs); throw error; }
    }

    int pendingCount() { return images.size() + results.size(); }

    void clear() {
        images.clear();
        results.clear();
    }

    private Pair<I, R> takePair(long timestampNs) {
        I image = images.get(timestampNs);
        R result = results.get(timestampNs);
        if (image != null && result != null) {
            images.remove(timestampNs);
            results.remove(timestampNs);
            return new Pair<>(timestampNs, image, result);
        }
        if (pendingCount() > maxPending) throw new IllegalStateException("Still pair queue exceeded its bound");
        return null;
    }
}
