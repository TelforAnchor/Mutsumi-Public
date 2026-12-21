// Preserve the server's field definitions and group them by the work they control.
const topics = [
  ['sharing', '音乐与视频', /^(omni_|video_|ffmpeg_|ffprobe_)/],
  ['speech', '语音转写', /^asr_/],
  ['voice', '语音合成', /^tts_/],
  ['perception', '桌面感知', /^(screen_|audio_tag|media_listen|resource_game_mode)/],
  ['schedule', '日程与天气', /^(weather_|life_|schedule_reading|web_research|emotion_half)/],
  ['retrieval', '记忆与归纳', /^(history_turns|recall_|summary_review_|system_summary|memory_|read_width|max_.*packets|gc_|packet_gc|resurface_|consolidate_)/],
]

export function configGroups(sections) {
  const result = new Map()
  for (const section of sections) {
    for (const field of section.fields) {
      const topic = topics.find(([, , pattern]) => pattern.test(field.key))
      const key = topic?.[0] || section.key
      if (!result.has(key)) result.set(key, { key, title: topic?.[1] || section.title, fields: [] })
      result.get(key).fields.push(field)
    }
  }
  return [...result.values()]
}

export function fieldMatches(field, query) {
  const text = [field.label, field.key, field.hint].join(' ').toLowerCase()
  return query.trim().toLowerCase().split(/\s+/).every(word => text.includes(word))
}
