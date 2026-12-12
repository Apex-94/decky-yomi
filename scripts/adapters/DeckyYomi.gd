## Attach to a persistent Node. Assign one dialogue widget in the inspector.
extends Node

@export var steam_app_id: String
@export var dialogue: Control

var _http := HTTPRequest.new()
var _url: String
var _candidate := ""
var _changed := 0
var _serial := 0
var _next_send := 0
var _next_sample := 0
var _last_state := "cleared"
var _sending := false


func _ready() -> void:
	if steam_app_id.is_empty() or steam_app_id.length() > 20 or not steam_app_id.is_valid_int() or steam_app_id.left(1) in ["+", "-"]:
		set_process(false)
		return
	_url = "http://127.0.0.1:8767/godot/" + steam_app_id
	add_child(_http)
	_http.timeout = 0.7
	_http.max_redirects = 0
	_http.body_size_limit = 1024


func _read_label() -> String:
	if not is_instance_valid(dialogue) or not dialogue.is_visible_in_tree():
		return ""
	if dialogue.modulate.a <= 0 or dialogue.self_modulate.a <= 0:
		return ""
	if dialogue is RichTextLabel:
		var rich := dialogue as RichTextLabel
		if not rich.is_finished() or (rich.visible_characters >= 0 and rich.visible_ratio < 1.0):
			return ""
		return rich.get_parsed_text()
	if dialogue is Label:
		var label := dialogue as Label
		if label.visible_characters < 0 or label.visible_ratio >= 1.0:
			return label.text
	return ""


func _process(_delta: float) -> void:
	var now := Time.get_ticks_msec()
	if now < _next_sample:
		return
	_next_sample = now + 50
	var text := _read_label()
	if text.length() > 2048 or text.strip_edges().is_empty():
		text = ""
	if text != _candidate:
		_candidate = text
		_changed = now
		_serial += 1
		_next_send = 0
	if _sending:
		return
	var state := "cleared" if text.is_empty() else "visible"
	if state == "visible" and now - _changed < 160:
		state = "partial"
	if state == _last_state and (state != "visible" or now < _next_send):
		return
	_last_state = state
	_next_send = now + 900
	_sending = true
	await _send(state, _serial)
	_sending = false


func _send(state: String, serial: int) -> void:
	if _http.request(_url, [], HTTPClient.METHOD_HEAD) != OK:
		return
	var response: Array = await _http.request_completed
	if response[0] != HTTPRequest.RESULT_SUCCESS or response[1] != 204 or serial != _serial:
		return
	var matched := false
	for header in response[2]:
		if header.to_lower() == "x-decky-yomi: godot-v1":
			matched = true
	if not matched or (state == "visible" and _candidate != _read_label()):
		return
	var payload := {"state": state, "utterance": str(serial)}
	if state == "visible":
		payload["text"] = _candidate
	var headers := PackedStringArray(["Content-Type: application/json"])
	if _http.request(_url, headers, HTTPClient.METHOD_POST, JSON.stringify(payload)) == OK:
		await _http.request_completed
