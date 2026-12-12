/* Decky Yomi managed RPG Maker adapter v1 */
/*:
 * @target MZ
 * @plugindesc Send the displayed message page to the local Decky Yomi listener.
 */
(function () {
    "use strict";
    if (typeof require !== "function" || typeof Window_Message === "undefined") return;
    var http;
    try { http = require("http"); } catch (ignore) { return; }

    var proto = Window_Message.prototype;
    if (typeof proto.newPage !== "function" || typeof proto.onEndOfText !== "function" ||
        typeof proto.updateMessage !== "function" || typeof proto.terminateMessage !== "function") return;

    var app = "__STEAM_APP_ID__";
    var page = 0, start = 0, owner = null, current = null;
    var pending = null, busy = false, last = "", lastTime = 0;
    // Keep only the latest pending state when the listener is slow or unavailable.
    function flush() {
        if (busy || !pending) return;
        var body = pending;
        pending = null;
        busy = true;
        var finished = false;
        function done() {
            if (finished) return;
            finished = true;
            busy = false;
            flush();
        }
        function send(method) {
            try {
                var req = http.request({
                    host: "127.0.0.1", port: 8767, method: method,
                    path: "/rpgmaker/" + app,
                    headers: { "Content-Type": "application/json" }
                }, function (res) {
                    res.on("error", done);
                    res.on("end", function () {
                        if (!finished && method === "HEAD" && !pending && res.statusCode === 204 &&
                            res.headers["x-decky-yomi"] === "rpgmaker-v1") send("POST");
                        else done();
                    });
                    res.resume();
                });
                req.on("error", done);
                req.setTimeout(700, function () { req.destroy(); done(); });
                req.end(method === "POST" ? body : undefined);
            } catch (ignore) { done(); }
        }
        // If the listener is off or another game is active, withhold the text.
        send("HEAD");
    }
    function emit(state, text, speaker) {
        var payload = JSON.stringify({state: state, text: text || "", speaker: speaker || "",
                                      utterance: String(page)});
        var now = Date.now();
        if (last === payload && (state !== "visible" || now - lastTime < 900)) return;
        last = pending = payload;
        lastTime = now;
        flush();
    }
    function clear() {
        owner = current = null;
        emit("cleared");
    }
    function visible(win) {
        return win && win.visible && win.isOpen() &&
            SceneManager._scene && SceneManager._scene._messageWindow === win;
    }
    function show(win, state) {
        if (win !== owner || !state || !visible(win)) return;
        // Use only characters consumed on this page. Later pages may already
        // exist in the text buffer while a wait or an input pause is active.
        var text = state.text.slice(start, state.index)
            .replace(/\x1b(?:[a-z]+|[^\r\n])(?:\[[^\]\r\n]*\])?/gi, "")
            .replace(/[\x00-\x09\x0b-\x1f]/g, "");
        if (!text.trim()) return;
        var speaker = typeof $gameMessage.speakerName === "function" ? $gameMessage.speakerName() : "";
        current = {text: text, speaker: String(speaker || "").slice(0,128)};
        emit("visible", text, current.speaker);
    }
    function wrap(name, before, after) {
        var base = proto[name];
        proto[name] = function () {
            try { if (before) before.apply(this, arguments); } catch (ignore) {}
            var result = base.apply(this, arguments);
            try { if (after) after.apply(this, arguments); } catch (ignore) {}
            return result;
        };
    }
    wrap("newPage", function (state) {
        owner = this;
        page++;
        start = state.index;
        current = null;
        emit("partial");
    });
    wrap("onEndOfText", function () { show(this, this._textState); });
    wrap("updateMessage", null, function () {
        if (this !== owner || !this._textState) return;
        if (this.pause) show(this, this._textState);
        else if (current) {
            current = null;
            emit("partial");
        }
    });
    wrap("terminateMessage", clear);
    setInterval(function () {
        if (!current) return;
        if (!visible(owner)) clear();
        else emit("visible", current.text, current.speaker);
    }, 1000);
})();
