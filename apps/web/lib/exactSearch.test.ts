import assert from "node:assert/strict";
import test from "node:test";

import {
	exactRepoPostsPipeline,
	exactResultsFirst,
	settleSearch,
	textSearchPostsPipeline,
	vectorSearchProjectsPipeline,
} from "./postQueries.ts";
import { PUBLIC_POST_FILTER } from "./publication.ts";

const testDbName = process.env.MONGODB_TEST_DB ?? "";
const uri = process.env.MONGODB_URI;
// Imported on demand, so the pure checks still run without installed packages.
const driver = await import("mongodb").catch(() => null);
const skip = !(driver && uri && testDbName.endsWith("_test"));

function post(url: string, extra: Record<string, unknown> = {}) {
	return {
		...PUBLIC_POST_FILTER,
		legacyDuplicateOf: undefined,
		project: { url, title: url.split("/").slice(-2).join("/") },
		rankScore: 10,
		postedAt: new Date(),
		...extra,
	};
}

test("an exact repo query finds only that public repo", { skip }, async () => {
	const client = await new driver!.MongoClient(uri!).connect();
	const posts = client.db(testDbName).collection("exact_search_posts");
	try {
		await posts.drop();
		await posts.insertMany(
			[
				post("https://github.com/acme/freefall"),
				post("https://github.com/acme/freefall-ui", { rankScore: 99 }),
				post("https://github.com/other/freefall", { portSyncStatus: "pending" }),
				post("https://github.com/legacy/freefall", { evidenceContractVersion: 1 }),
			],
			{ ignoreUndefined: true },
		);
		for (const query of [
			"Acme/Freefall",
			"freefall",
			"https://github.com/acme/freefall/",
		]) {
			const pipeline = exactRepoPostsPipeline(query, 5);
			assert.ok(pipeline, query);
			const found = await posts.aggregate(pipeline).toArray();
			assert.deepEqual(
				found.map((row) => row.project.url),
				["https://github.com/acme/freefall"],
				query,
			);
		}
	} finally {
		await posts.drop();
		await client.close();
	}
});

test("a sentence is not treated as a repo name", () => {
	assert.equal(exactRepoPostsPipeline("voice agent for macOS", 5), null);
	assert.equal(exactRepoPostsPipeline("(a+)+", 5), null);
});

test("exact matches lead and are not repeated", () => {
	const item = (url: string) => ({ project: { url } });
	assert.deepEqual(
		exactResultsFirst([item("b")], [item("a"), item("b")], 2),
		[item("b"), item("a")],
	);
});

test("both search legs apply the whole public filter", () => {
	const textMatch = textSearchPostsPipeline("x", 5).find((s) => "$match" in s);
	assert.deepEqual(textMatch?.$match, PUBLIC_POST_FILTER);
	const lookup = vectorSearchProjectsPipeline([0.1], 5).find(
		(s) => "$lookup" in s,
	);
	assert.deepEqual(lookup?.$lookup.pipeline[0], { $match: PUBLIC_POST_FILTER });
});

const row = (url: string) => ({ project: { url } });
const outage = () => Promise.reject(new Error("search down"));

test("exact matches survive a ranked search outage", async () => {
	const found = await settleSearch(Promise.resolve([row("a")]), outage(), 5);
	assert.deepEqual(found, [row("a")]);
});

test("ranked results survive an exact lookup outage", async () => {
	const found = await settleSearch(outage(), Promise.resolve([row("b")]), 5);
	assert.deepEqual(found, [row("b")]);
});

test("a search with nothing to show reports the outage", async () => {
	await assert.rejects(
		settleSearch(Promise.resolve([]), outage(), 5),
		/search down/,
	);
});

test("ranked search results break ties by project URL", () => {
	for (const pipeline of [
		textSearchPostsPipeline("x", 5),
		exactRepoPostsPipeline("x", 5)!,
	]) {
		const sorts = pipeline.flatMap((s) => ("$sort" in s ? [s.$sort] : []));
		assert.deepEqual(sorts.at(-1), {
			rankScore: -1,
			postedAt: -1,
			"project.url": 1,
		});
	}
});
