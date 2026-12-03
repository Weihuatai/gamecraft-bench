extends SceneTree

var config: Dictionary
var game: Node
var frame := 0
var cursor := 0
var pending_releases: Array[String] = []
var buttons := 0
var pointer := Vector2.ZERO


func _initialize() -> void:
	_start.call_deferred()


func _start() -> void:
	var path := OS.get_environment("GAMECRAFT_ENGINE_REPLAY_CONFIG")
	var parsed = JSON.parse_string(FileAccess.get_file_as_string(path))
	if not parsed is Dictionary:
		_fail("Expected a replay configuration")
		return
	config = parsed
	root.size = Vector2i(config.viewport[0], config.viewport[1])
	root.content_scale_size = root.size
	Input.use_accumulated_input = false
	seed(0)
	var scene := load(ProjectSettings.get_setting("application/run/main_scene")) as PackedScene
	if scene == null:
		_fail("Could not load the main scene")
		return
	game = scene.instantiate()
	root.add_child(game)
	current_scene = game
	process_frame.connect(_run_frame)
	RenderingServer.frame_post_draw.connect(_capture_frame)


func _run_frame() -> void:
	if frame >= int(config.trace.duration_frames):
		var state := FileAccess.open(config.result, FileAccess.WRITE)
		if state == null or cursor != config.trace.events.size():
			_fail("Could not complete the replay")
			return
		state.store_string(JSON.stringify(_final_state()))
		state.close()
		quit()
		return
	for keycode in pending_releases:
		_send_key(keycode, false)
	pending_releases.clear()
	while cursor < config.trace.events.size() and int(config.trace.events[cursor].frame) == frame:
		_send(config.trace.events[cursor])
		cursor += 1
	frame += 1


func _capture_frame() -> void:
	if frame == 0 or frame > int(config.trace.duration_frames):
		return
	var path: String = config.frames.path_join("frame_%05d.png" % (frame - 1))
	if FileAccess.file_exists(path):
		return
	var image := root.get_texture().get_image()
	if not image:
		_fail("Could not read rendered frame %d" % (frame - 1))
		return
	var size := Vector2i(config.record_size[0], config.record_size[1])
	if image.get_size() != size:
		image.resize(size.x, size.y, Image.INTERPOLATE_LANCZOS)
	if image.save_png(path) != OK:
		_fail("Could not save rendered frame %d" % (frame - 1))


func _send_key(keycode: String, pressed: bool) -> void:
	var aliases := {"ESCAPE": KEY_ESCAPE, "SPACE": KEY_SPACE, "ENTER": KEY_ENTER,
		"RIGHT": KEY_RIGHT, "LEFT": KEY_LEFT, "UP": KEY_UP, "DOWN": KEY_DOWN}
	var input := InputEventKey.new()
	input.keycode = aliases.get(keycode, OS.find_keycode_from_string(keycode))
	input.physical_keycode = input.keycode
	input.pressed = pressed
	Input.parse_input_event(input)


func _send(event: Dictionary) -> void:
	match event.type:
		"key_press", "key_down", "key_up":
			_send_key(event.keycode, event.type != "key_up")
			if event.type == "key_press":
				pending_releases.append(event.keycode)
		"mouse_move":
			var motion := InputEventMouseMotion.new()
			motion.position = Vector2(event.x, event.y)
			motion.global_position = motion.position
			motion.relative = motion.position - pointer
			motion.button_mask = buttons
			pointer = motion.position
			Input.parse_input_event(motion)
		"mouse_click", "mouse_down", "mouse_up":
			var input := InputEventMouseButton.new()
			input.position = Vector2(event.x, event.y)
			input.global_position = input.position
			pointer = input.position
			input.button_index = MOUSE_BUTTON_LEFT if event.button == "left" else MOUSE_BUTTON_RIGHT
			var mask := MOUSE_BUTTON_MASK_LEFT if event.button == "left" else MOUSE_BUTTON_MASK_RIGHT
			input.pressed = event.type != "mouse_up"
			buttons = (buttons | mask) if input.pressed else (buttons & ~mask)
			input.button_mask = buttons
			Input.parse_input_event(input)
			if event.type == "mouse_click":
				var release := input.duplicate() as InputEventMouseButton
				release.pressed = false
				buttons &= ~mask
				release.button_mask = buttons
				Input.parse_input_event(release)


func _final_state() -> Dictionary:
	# Record the fields used to validate the original Neon Arena traces.
	var flight = game.get("flight")
	if flight is Object and flight.has_method("score"):
		return {"mode": game.get("mode"), "wave": flight.wave,
			"hull": flight.hull, "score": flight.score()}
	return {}


func _fail(message: String) -> void:
	push_error(message)
	quit(2)
