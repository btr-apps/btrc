/* The browser's storage behind the page's in-memory files (PersistentStore.h).
 *
 * Module.btrcStore keeps the registered roots and the storage. Each saved
 * entry is named by its absolute path: in OPFS as nested directories and
 * files, in IndexedDB as one record a path in the store "entries" of the
 * database "btrc-files", {dir: true} or {dir: false, data: bytes}. A file
 * is written again only when its inode, size or modification time changed
 * since it was last saved or restored. */

#include "PersistentStore.h"

#include <emscripten.h>
#include <stddef.h>

/* The store's state, path helpers and the choice of storage. */
EM_JS(void, btrcJsStoreInstallCore, (void), {
	if (Module.btrcStore) return;
	var S = {roots: [], backend: "", ops: null, stamps: Object.create(null)};
	Module.btrcStore = S;
	S.segments = function(path) { return path.split("/").filter(function(part) { return part.length > 0; }); };
	S.under = function(path) {
		return S.roots.some(function(root) { return path === root || path.indexOf(root + "/") === 0; });
	};
	S.parent = function(path) { var cut = path.lastIndexOf("/"); return cut <= 0 ? "/" : path.slice(0, cut); };
	S.stamp = function(path) { var stat = FS.stat(path); return stat.ino + ":" + stat.size + ":" + (+stat.mtime); };
	S.forget = function(path) {
		for (var key in S.stamps) {
			if (key === path || key.indexOf(path + "/") === 0) delete S.stamps[key];
		}
	};
});

EM_ASYNC_JS(int, btrcJsStoreOpenOpfs, (void), {
	try {
		if (typeof FileSystemFileHandle === "undefined" || !("createWritable" in FileSystemFileHandle.prototype)) return 0;
		Module.btrcStore.opfs = await navigator.storage.getDirectory();
		return 1;
	} catch (refused) {
		return 0;
	}
});

EM_ASYNC_JS(int, btrcJsStoreOpenIndexedDb, (void), {
	try {
		Module.btrcStore.db = await new Promise(function(resolve, reject) {
			var request = indexedDB.open("btrc-files", 1);
			request.onupgradeneeded = function() { request.result.createObjectStore("entries"); };
			request.onsuccess = function() { resolve(request.result); };
			request.onerror = function() { reject(request.error); };
		});
		return 1;
	} catch (refused) {
		return 0;
	}
});

EM_JS(void, btrcJsStoreUnavailable, (void), {
	Module.btrcStore.backend = "none";
});

/* Saved entries in the origin private file system. */
EM_JS(void, btrcJsStoreInstallOpfs, (void), {
	var S = Module.btrcStore;
	S.backend = "opfs";
	var O = {};
	S.ops = O;
	O.dir = async function(parts, create) {
		var directory = S.opfs;
		for (var i = 0; i < parts.length; i++) directory = await directory.getDirectoryHandle(parts[i], {create: create});
		return directory;
	};
	O.put = async function(path, data) {
		var parts = S.segments(path);
		var directory = await O.dir(parts.slice(0, -1), true);
		var handle = await directory.getFileHandle(parts[parts.length - 1], {create: true});
		var writer = await handle.createWritable();
		await writer.write(data);
		await writer.close();
	};
	O.mkdir = async function(path) { await O.dir(S.segments(path), true); };
	O.list = async function(path) {
		var directory;
		try { directory = await O.dir(S.segments(path), false); } catch (missing) { return []; }
		var names = [];
		var keys = directory.keys();
		for (;;) {
			var next = await keys.next();
			if (next.done) break;
			names.push(next.value);
		}
		return names;
	};
	O.remove = async function(path) {
		var parts = S.segments(path);
		try {
			var directory = await O.dir(parts.slice(0, -1), false);
			await directory.removeEntry(parts[parts.length - 1], {recursive: true});
		} catch (failure) {
			if (!failure || failure.name !== "NotFoundError") throw failure;
		}
	};
	O.walk = async function(root) {
		var found = [];
		var start;
		try { start = await O.dir(S.segments(root), false); } catch (missing) { return found; }
		var queue = [[root, start]];
		for (var index = 0; index < queue.length; index++) {
			var item = queue[index];
			queue[index] = null;
			var entries = item[1].entries();
			for (;;) {
				var next = await entries.next();
				if (next.done) break;
				var path = item[0] + "/" + next.value[0];
				var handle = next.value[1];
				if (handle.kind === "directory") {
					found.push({path: path, dir: true});
					queue.push([path, handle]);
				} else {
					var file = await handle.getFile();
					found.push({path: path, dir: false, data: new Uint8Array(await file.arrayBuffer())});
				}
			}
		}
		return found;
	};
});

/* Saved entries in IndexedDB, for browsers without a writable OPFS. */
EM_JS(void, btrcJsStoreInstallIndexedDb, (void), {
	var S = Module.btrcStore;
	S.backend = "indexeddb";
	var I = {};
	S.ops = I;
	I.run = function(mode, body) {
		return new Promise(function(resolve, reject) {
			var transaction = S.db.transaction("entries", mode);
			var result;
			transaction.oncomplete = function() { resolve(result); };
			transaction.onerror = function() { reject(transaction.error); };
			transaction.onabort = function() { reject(transaction.error); };
			body(transaction.objectStore("entries"), function(value) { result = value; });
		});
	};
	I.below = function(path) { return IDBKeyRange.bound(path + "/", path + "/" + String.fromCharCode(65535)); };
	I.parents = function(store, path) {
		var parts = S.segments(path);
		var prefix = "";
		for (var i = 0; i < parts.length - 1; i++) {
			prefix += "/" + parts[i];
			if (S.under(prefix)) store.put({dir: true}, prefix);
		}
	};
	I.put = function(path, data) {
		return I.run("readwrite", function(store) {
			I.parents(store, path);
			store.put({dir: false, data: data}, path);
		});
	};
	I.mkdir = function(path) {
		return I.run("readwrite", function(store) {
			I.parents(store, path);
			store.put({dir: true}, path);
		});
	};
	I.list = function(path) {
		return I.run("readonly", function(store, set) {
			var request = store.getAllKeys(I.below(path));
			request.onsuccess = function() {
				var prefix = path + "/";
				set(request.result.map(String).filter(function(key) { return key.indexOf("/", prefix.length) < 0; }).map(function(key) { return key.slice(prefix.length); }));
			};
		});
	};
	I.remove = function(path) {
		return I.run("readwrite", function(store) {
			store.delete(path);
			store.delete(I.below(path));
		});
	};
	I.walk = function(root) {
		return I.run("readonly", function(store, set) {
			var keys = store.getAllKeys(I.below(root));
			var values = store.getAll(I.below(root));
			values.onsuccess = function() {
				set(keys.result.map(function(key, index) {
					var value = values.result[index];
					return {path: String(key), dir: !!value.dir, data: value.data};
				}));
			};
		});
	};
});

/* Saving a descriptor's file or directory, and restoring a root. */
EM_JS(void, btrcJsStoreInstallSync, (void), {
	var S = Module.btrcStore;
	if (S.saveDir) return;
	S.saveFile = async function(path) {
		var stamp = S.stamp(path);
		if (S.stamps[path] === stamp) return;
		await S.ops.put(path, FS.readFile(path));
		S.stamps[path] = stamp;
	};
	S.saveDir = async function(path) {
		await S.ops.mkdir(path);
		var names = FS.readdir(path).filter(function(name) { return name !== "." && name !== ".."; });
		var saved = await S.ops.list(path);
		var present = new Set(names);
		var persisted = new Set(saved);
		for (var i = 0; i < saved.length; i++) {
			if (!present.has(saved[i])) {
				await S.ops.remove(path + "/" + saved[i]);
				S.forget(path + "/" + saved[i]);
			}
		}
		for (var j = 0; j < names.length; j++) {
			var child = path + "/" + names[j];
			var mode = FS.lstat(child).mode;
			if (FS.isDir(mode)) {
				if (!persisted.has(names[j])) await S.ops.mkdir(child);
			} else if (FS.isFile(mode)) {
				await S.saveFile(child);
			}
		}
	};
});

EM_JS(int, btrcJsStoreKind, (int descriptor), {
	try {
		var S = Module.btrcStore;
		if (S.roots.length === 0) return 0;
		var stream = FS.getStream(descriptor);
		if (!stream || !stream.node) return 0;
		var path = FS.getPath(stream.node);
		if (!S.under(path)) return 0;
		var found;
		try { found = FS.lookupPath(path, {follow: false}).node; } catch (unlinked) { return 0; }
		if (found !== stream.node) return 0;
		return FS.isDir(stream.node.mode) ? 2 : (FS.isFile(stream.node.mode) ? 1 : 0);
	} catch (failure) {
		return -1;
	}
});

EM_ASYNC_JS(int, btrcJsStoreRestore, (const char *name, int directoryMode, int fileMode), {
	try {
		var S = Module.btrcStore;
		var root = UTF8ToString(name);
		if (S.roots.indexOf(root) >= 0) return 0;
		var entries = await S.ops.walk(root);
		for (var i = 0; i < entries.length; i++) {
			var entry = entries[i];
			if (entry.dir) {
				FS.mkdirTree(entry.path, directoryMode);
			} else {
				FS.mkdirTree(S.parent(entry.path), directoryMode);
				FS.writeFile(entry.path, entry.data);
				FS.chmod(entry.path, fileMode);
				S.stamps[entry.path] = S.stamp(entry.path);
			}
		}
		S.roots.push(root);
		return entries.length;
	} catch (failure) {
		return -1;
	}
});

EM_ASYNC_JS(int, btrcJsStoreSave, (int descriptor, int directory), {
	try {
		var S = Module.btrcStore;
		var path = FS.getPath(FS.getStream(descriptor).node);
		if (directory) await S.saveDir(path);
		else await S.saveFile(path);
		return 1;
	} catch (failure) {
		return 0;
	}
});

EM_JS(int, btrcJsStoreBackendCode, (void), {
	var backend = Module.btrcStore ? Module.btrcStore.backend : "";
	return backend === "opfs" ? 1 : (backend === "indexeddb" ? 2 : (backend === "none" ? 3 : 0));
});

#include "PersistentStorePolicy.generated.h"
