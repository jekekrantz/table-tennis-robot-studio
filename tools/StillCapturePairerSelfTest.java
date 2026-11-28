package studio.tabletennis.robot;

public final class StillCapturePairerSelfTest {
    private static void require(boolean condition, String message) {
        if (!condition) throw new AssertionError(message);
    }

    public static void main(String[] args) {
        StillCapturePairer<byte[], String> pairer = new StillCapturePairer<>(2);
        byte[] imageFirst = new byte[]{1, 2};
        require(pairer.addImage(10L, imageFirst) == null, "image-first waits for result");
        StillCapturePairer.Pair<byte[], String> imageFirstPair = pairer.addResult(10L, "result-10");
        require(imageFirstPair != null && imageFirstPair.image == imageFirst && "result-10".equals(imageFirstPair.result), "image-first pairs by exact timestamp");

        require(pairer.addResult(20L, "result-20") == null, "result-first waits for image");
        StillCapturePairer.Pair<byte[], String> resultFirstPair = pairer.addImage(20L, new byte[]{3});
        require(resultFirstPair != null && "result-20".equals(resultFirstPair.result), "result-first pairs by exact timestamp");

        pairer.addImage(30L, new byte[]{4});
        pairer.addResult(31L, "different-timestamp");
        require(pairer.pendingCount() == 2, "unmatched timestamps remain separate");
        pairer.clear();
        require(pairer.pendingCount() == 0, "clear releases unmatched buffers");

        pairer.addImage(40L, new byte[]{5});
        pairer.addResult(41L, "result-41");
        boolean bounded = false;
        try { pairer.addImage(42L, new byte[]{6}); }
        catch (IllegalStateException expected) { bounded = true; }
        require(bounded && pairer.pendingCount() == 2, "overflow is rejected without retaining an extra buffer");
        pairer.clear();
        System.out.println("StillCapturePairer self-test: PASS");
    }
}
