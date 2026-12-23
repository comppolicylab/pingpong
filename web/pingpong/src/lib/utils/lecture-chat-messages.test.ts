import { describe, expect, it } from 'vitest';
import type { Content } from '#lib/api.ts';
import type { Message } from '#lib/stores/thread.ts';
import { lectureChatContent, lectureChatMessages } from './lecture-chat-messages';

function message(id: string, content: Content[], role = 'assistant'): Message {
	return { data: { id, role, content } } as Message;
}
const search = { type: 'web_search_call', step_id: 'search', status: 'in_progress' } as Content;
const reasoning = {
	type: 'reasoning',
	step_id: 'reason',
	summary: [],
	status: 'in_progress'
} as Content;
const answer: Content = {
	type: 'text',
	text: { value: 'An answer with sources.', annotations: [] }
};

describe('lecture chat activity', () => {
	it('keeps one thinking row through pending, reasoning and search steps', () => {
		const user = message('user', [answer], 'user');
		const pending = message('pending', []);
		const thinking = message('thinking', [reasoning]);
		const searching = message('searching', [search]);
		expect(lectureChatMessages([user, pending], true)).toEqual([user, pending]);
		expect(lectureChatMessages([user, pending, thinking, searching], true)).toEqual([
			user,
			searching
		]);
		expect(lectureChatContent(searching.data.content)).toEqual([]);
	});

	it('retains the reply and its annotations but no search or reasoning details', () => {
		const reply = message('reply', [reasoning, search, answer]);
		expect(lectureChatMessages([reply], false)).toEqual([reply]);
		expect(lectureChatContent(reply.data.content)).toEqual([answer]);
	});

	it('removes activity-only rows on completion or failure', () => {
		const user = message('user', [answer], 'user');
		expect(lectureChatMessages([user, message('searching', [search, reasoning])], false)).toEqual([
			user
		]);
		expect(lectureChatMessages([user, message('empty', [])], false)).toEqual([user]);
	});
});
