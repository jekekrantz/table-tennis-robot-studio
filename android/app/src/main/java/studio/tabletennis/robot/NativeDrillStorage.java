package studio.tabletennis.robot;

import android.app.Activity;
import android.content.Intent;
import android.content.SharedPreferences;
import android.database.Cursor;
import android.net.Uri;
import android.os.Environment;
import android.provider.DocumentsContract;
import android.util.Base64;
import android.webkit.WebView;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.io.InputStream;
import java.io.OutputStream;
import java.util.ArrayList;
import java.util.List;

/** Chooses local recording storage and keeps access to user-selected document folders. */
final class NativeDrillStorage {
    private static final int PICK_FOLDER = 1005;
    private static final String TREE_KEY = "folder";
    private static final String LABEL_KEY = "folderLabel";
    private static final String ARCHIVE_KEY = "archive:";
    private static final String PREFIX = "drill-run-";

    record Run(String id, File directory, Uri folder) {
        boolean contains(String name) {
            return name.startsWith(id + "-") || name.equals(id + ".mp4") || name.equals(id + ".wav");
        }
    }

    private final Activity activity;
    private final WebView webView;
    private final SharedPreferences preferences;
    private final File internal;
    private volatile Run active;
    private InputStream archiveDownload;
    private final byte[] downloadBuffer = new byte[512 * 1024];

    NativeDrillStorage(Activity activity, WebView webView) {
        this.activity = activity;
        this.webView = webView;
        this.preferences = activity.getSharedPreferences("drill-recording-storage", Activity.MODE_PRIVATE);
        this.internal = new File(activity.getFilesDir(), "developer-captures");
    }

    private List<File> removableDirectories() {
        List<File> directories = new ArrayList<>();
        for (File root : activity.getExternalFilesDirs(null)) {
            if (root != null && Environment.isExternalStorageRemovable(root)
                    && Environment.MEDIA_MOUNTED.equals(Environment.getExternalStorageState(root))) {
                directories.add(new File(root, "drill-recordings"));
            }
        }
        return directories;
    }

    private File automaticDirectory() {
        for (File directory : removableDirectories()) {
            if ((directory.isDirectory() || directory.mkdirs()) && directory.canWrite()) return directory;
        }
        return internal;
    }

    String settings() {
        JSONObject result = new JSONObject();
        try {
            File directory = automaticDirectory();
            Uri folder = chosenFolder();
            result.put("mode", folder == null ? "automatic" : "folder");
            result.put("label", folder == null ? (directory.equals(internal) ? "Internal storage" : "SD card")
                    : preferences.getString(LABEL_KEY, "Selected folder"));
            result.put("automaticLabel", directory.equals(internal) ? "Internal storage" : "SD card");
            result.put("availableBytes", directory.getUsableSpace());
        } catch (Exception failure) { return error(failure.getMessage()); }
        return result.toString();
    }

    synchronized String begin(String id) {
        if (!validId(id) || active != null) return error("Recording storage is already in use or the run ID is invalid.");
        try {
            Uri folder = chosenFolder();
            if (folder != null) readWritableFolderLabel(folder);
            File directory = automaticDirectory();
            if ((!directory.isDirectory() && !directory.mkdirs()) || !directory.canWrite()) {
                throw new IllegalStateException("Recording storage is unavailable.");
            }
            JSONObject result = new JSONObject(settings());
            if (result.has("error")) return result.toString();
            result.put("stagingVolume", directory.equals(internal) ? "internal" : "removable");
            result.put("availableBytes", directory.getUsableSpace());
            active = new Run(id, directory, folder);
            return result.toString();
        } catch (Exception failure) { return error(failure.getMessage()); }
    }

    synchronized void end(String id) {
        if (active != null && active.id().equals(id)) active = null;
    }

    File outputFile(String name) {
        Run run = active;
        return new File(run != null && run.contains(name) ? run.directory() : internal, name);
    }

    long usableSpace() {
        Run run = active;
        return (run == null ? internal : run.directory()).getUsableSpace();
    }

    File findRecording(String name) {
        if (!name.startsWith(PREFIX)) return null;
        for (File directory : removableDirectories()) {
            File candidate = new File(directory, name);
            if (candidate.isFile()) return candidate;
        }
        return null;
    }

    Run activeRun(String id) {
        Run run = active;
        return run != null && run.id().equals(id) ? run : null;
    }

    void pickFolder() {
        activity.runOnUiThread(() -> {
            if (active != null) return;
            Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT_TREE);
            intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_GRANT_WRITE_URI_PERMISSION
                    | Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION | Intent.FLAG_GRANT_PREFIX_URI_PERMISSION);
            try { activity.startActivityForResult(intent, PICK_FOLDER); }
            catch (RuntimeException failure) { notifySettings(error(failure.getMessage())); }
        });
    }

    synchronized String useAutomatic() {
        if (active != null) return error("Finish the recording before changing its folder.");
        preferences.edit().remove(TREE_KEY).remove(LABEL_KEY).apply();
        return settings();
    }

    synchronized void onActivityResult(int requestCode, int resultCode, Intent data) {
        if (requestCode != PICK_FOLDER || resultCode != Activity.RESULT_OK || data == null || data.getData() == null) return;
        if (active != null) {
            notifySettings(error("Finish the recording before changing its folder."));
            return;
        }
        try {
            Uri folder = data.getData();
            int grant = data.getFlags() & (Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_GRANT_WRITE_URI_PERMISSION);
            activity.getContentResolver().takePersistableUriPermission(folder, grant);
            String label = readWritableFolderLabel(folder);
            if (!preferences.edit().putString(TREE_KEY, folder.toString()).putString(LABEL_KEY, label).commit()) {
                throw new IllegalStateException("Could not save the recording folder.");
            }
            notifySettings(settings());
        } catch (Exception failure) { notifySettings(error(failure.getMessage())); }
    }

    private String readWritableFolderLabel(Uri tree) throws Exception {
        boolean granted = activity.getContentResolver().getPersistedUriPermissions().stream()
                .anyMatch(permission -> tree.equals(permission.getUri()) && permission.isReadPermission() && permission.isWritePermission());
        if (!granted) throw new IllegalStateException("Choose the recording folder again to restore its access.");
        Uri root = treeRoot(tree);
        String[] columns = {DocumentsContract.Document.COLUMN_DISPLAY_NAME, DocumentsContract.Document.COLUMN_FLAGS};
        try (Cursor row = activity.getContentResolver().query(root, columns, null, null, null)) {
            if (row != null && row.moveToFirst()
                    && (row.getInt(1) & DocumentsContract.Document.FLAG_DIR_SUPPORTS_CREATE) != 0) {
                return row.getString(0);
            }
        }
        throw new IllegalStateException("The selected recording folder is unavailable or read-only.");
    }

    private Uri chosenFolder() {
        String value = preferences.getString(TREE_KEY, null);
        return value == null ? null : Uri.parse(value);
    }

    static Uri treeRoot(Uri tree) {
        return DocumentsContract.buildDocumentUriUsingTree(tree, DocumentsContract.getTreeDocumentId(tree));
    }

    Uri createArchive(Run run) throws Exception {
        return DocumentsContract.createDocument(activity.getContentResolver(), treeRoot(run.folder()),
                "application/zip", run.id() + ".zip");
    }

    void rememberArchive(String id, Uri archive) {
        if (!preferences.edit().putString(ARCHIVE_KEY + id, archive.toString()).commit()) {
            throw new IllegalStateException("Could not save the recording archive reference.");
        }
    }

    Uri archive(String id) {
        if (!validId(id)) return null;
        String value = preferences.getString(ARCHIVE_KEY + id, null);
        return value == null ? null : Uri.parse(value);
    }

    String files(String id) {
        JSONObject result = new JSONObject();
        if (!validId(id)) return error("Invalid recording ID.");
        try {
            Uri archive = archive(id);
            if (archive != null) {
                result.put("archiveUri", archive.toString());
            } else {
                JSONArray files = new JSONArray();
                List<File> directories = removableDirectories();
                directories.add(internal);
                for (File directory : directories) {
                    Run lookup = new Run(id, directory, null);
                    File[] matches = directory.listFiles(file -> file.isFile() && lookup.contains(file.getName()));
                    if (matches != null) for (File file : matches) files.put(file.getAbsolutePath());
                }
                result.put("files", files);
            }
            return result.toString();
        } catch (Exception failure) { return error(failure.getMessage()); }
    }

    synchronized String openArchiveDownload(String id) {
        closeArchiveDownload();
        try {
            Uri archive = archive(id);
            if (archive == null) throw new IllegalStateException("The recording archive is unavailable.");
            archiveDownload = activity.getContentResolver().openInputStream(archive);
            if (archiveDownload == null) throw new IllegalStateException("Could not open the recording archive.");
            return "{\"ok\":true}";
        } catch (Exception failure) { return error(failure.getMessage()); }
    }

    synchronized String readArchiveDownload() {
        if (archiveDownload == null) return error("No recording archive is open.");
        try {
            int count = archiveDownload.read(downloadBuffer);
            if (count < 0) {
                closeArchiveDownload();
                return "{\"done\":true}";
            }
            return "{\"chunk\":" + JSONObject.quote(Base64.encodeToString(downloadBuffer, 0, count, Base64.NO_WRAP)) + "}";
        } catch (Exception failure) {
            closeArchiveDownload();
            return error(failure.getMessage());
        }
    }

    synchronized void closeArchiveDownload() {
        if (archiveDownload == null) return;
        try { archiveDownload.close(); }
        catch (Exception ignored) {}
        archiveDownload = null;
    }

    private void notifySettings(String json) {
        webView.evaluateJavascript("window.__drillStorageChanged&&window.__drillStorageChanged(" + JSONObject.quote(json) + ")", null);
    }

    private static boolean validId(String id) {
        return id != null && id.matches("drill-run-[A-Za-z0-9_-]+");
    }

    static String error(String message) {
        return "{\"error\":" + JSONObject.quote(message == null ? "Recording storage is unavailable." : message) + "}";
    }
}
