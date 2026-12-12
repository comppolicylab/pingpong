import { expect, it } from 'vitest';
import { replaceLectureSlideVisual } from './lectureSlideReplacement';

it('replaces the visual while preserving slide position, narration and notes', () => {
	const page = {
		id: 20,
		position: 3,
		content_kind: 'slide' as const,
		source_page_number: 2,
		narration_text: 'Keep this [[lead=>leed]] narration.',
		user_notes: 'Keep these notes.',
		extracted_text: 'Old typo'
	};
	const result = replaceLectureSlideVisual(
		page,
		{
			id: 100,
			content_kind: 'image',
			filename: 'fixed.png',
			content_type: 'image/png',
			size: 100,
			has_audio: false
		},
		'blob:fixed'
	);
	expect(result).toMatchObject({
		id: 20,
		position: 3,
		content_kind: 'image',
		media_stored_object_id: 100,
		media_url: 'blob:fixed',
		narration_text: page.narration_text,
		user_notes: page.user_notes,
		source_page_number: null,
		extracted_text: null
	});
});
