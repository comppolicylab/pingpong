import type { LectureSlideContentItemInput, LectureSlideMediaUpload } from './api';

export const replaceLectureSlideVisual = <T extends LectureSlideContentItemInput>(
	page: T,
	media: LectureSlideMediaUpload,
	previewUrl: string
) => ({
	...page,
	content_kind: media.content_kind,
	source_page_number: null,
	media_stored_object_id: media.id,
	media_url: previewUrl,
	media_content_type: media.content_type,
	media_filename: media.filename,
	media_has_audio: media.has_audio,
	media_duration_ms: media.duration_ms,
	media_width_px: media.width_px,
	media_height_px: media.height_px,
	video_muted:
		media.content_kind === 'video' && (!media.has_audio || !!page.narration_text?.trim()),
	title: null,
	extracted_text: null,
	image_description: null
});
