"use strict";

const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const assert = require("node:assert/strict");
const { initializeTestEnvironment, assertFails, assertSucceeds } = require("@firebase/rules-unit-testing");
const { collection, doc, getDoc, getDocs, setDoc, updateDoc, deleteDoc, writeBatch, Timestamp } = require("firebase/firestore");

const PROJECT_ID = "demo-led-case-privacy";
const CNR = "ABCD1234EFGH5678";
const now = () => Timestamp.fromDate(new Date("2026-10-27T12:00:00.000Z"));
let testEnv;

async function createRegisteredCase(db, caseId, data) {
  const batch = writeBatch(db);
  batch.set(doc(db, `cases/${caseId}`), data);
  batch.set(doc(db, `users/${data.ownerUid}/case_cuid_registry/${data.cuid}`), {
    uid: data.ownerUid, cuid: data.cuid, caseId, updatedAt: now(),
  });
  await batch.commit();
}

function freeStub(uid, caseId) {
  return {
    ownerUid: uid, userId: uid, cuid: CNR, cnrNumber: CNR, caseNumber: CNR,
    createdAt: now(), updatedAt: now(), lastUpdated: now(), cloudVersion: 1,
    cloudStorageMode: "cnr_only",
  };
}

test.before(async () => {
  testEnv = await initializeTestEnvironment({
    projectId: PROJECT_ID,
    firestore: { rules: fs.readFileSync(path.join(__dirname, "..", "firestore.rules"), "utf8") },
  });
});

test.beforeEach(async () => {
  await testEnv.clearFirestore();
  await testEnv.withSecurityRulesDisabled(async (context) => {
    const db = context.firestore();
    await setDoc(doc(db, "users/user-subscriber"), { subscription: { tier: "cloud_subscriber" } });
    await setDoc(doc(db, "led_id_directory/0042-2026"), { uid: "user-b", ledId: "0042-2026", name: "Advocate B", profileCompleted: true });
  });
});

test.after(async () => { await testEnv.cleanup(); });

test("Free users may create a minimal CNR-only cloud registration", async () => {
  const db = testEnv.authenticatedContext("user-a").firestore();
  await assertSucceeds(createRegisteredCase(db, "case-a", freeStub("user-a", "case-a")));
});

test("Free users cannot upload private case fields to the cloud", async () => {
  const db = testEnv.authenticatedContext("user-a").firestore();
  await assertFails(createRegisteredCase(db, "case-private", {
    ...freeStub("user-a", "case-private"), caseTitle: "Private client case",
    clientName: "Confidential", notes: ["Private note"], documents: [{ name: "brief.pdf" }],
  }));
});

test("Cloud Subscribers may store their own full case record", async () => {
  const db = testEnv.authenticatedContext("user-subscriber").firestore();
  await assertSucceeds(createRegisteredCase(db, "subscriber-case", {
    ownerUid: "user-subscriber", userId: "user-subscriber", cuid: CNR,
    cnrNumber: CNR, caseNumber: CNR, cloudStorageMode: "full",
    caseTitle: "Subscriber private case", clientName: "Client A",
    notes: ["Private note"], documents: [], status: "active",
  }));
});

test("case owner and CNR identity cannot be reassigned by a client update", async () => {
  const db = testEnv.authenticatedContext("user-subscriber").firestore();
  await createRegisteredCase(db, "immutable-case", {
    ownerUid: "user-subscriber", userId: "user-subscriber",
    ownerLedId: "0001-2026", cuid: CNR,
    cnrNumber: CNR, caseNumber: CNR, cloudStorageMode: "full",
    caseTitle: "Private subscriber case", clientName: "Client A",
  });

  await assertFails(setDoc(doc(db, "cases/immutable-case"), {
    ownerUid: "user-b", userId: "user-b", cuid: CNR,
    cnrNumber: CNR, caseNumber: CNR, cloudStorageMode: "full",
    caseTitle: "Private subscriber case", clientName: "Client A",
  }));

  await assertFails(setDoc(doc(db, "cases/immutable-case"), {
    ownerUid: "user-subscriber", userId: "user-subscriber",
    cuid: "WXYZ1234EFGH5678", cnrNumber: "WXYZ1234EFGH5678",
    caseNumber: "WXYZ1234EFGH5678", cloudStorageMode: "full",
    caseTitle: "Private subscriber case", clientName: "Client A",
  }));

  await assertFails(setDoc(doc(db, "cases/immutable-case"), {
    ownerUid: "user-subscriber", userId: "user-subscriber",
    ownerLedId: "0002-2026", cuid: CNR,
    cnrNumber: CNR, caseNumber: CNR, cloudStorageMode: "full",
    caseTitle: "Private subscriber case", clientName: "Client A",
  }));
});

test("a stale legacy userId cannot expose a case owned by another advocate", async () => {
  await testEnv.withSecurityRulesDisabled(async (context) => {
    await setDoc(doc(context.firestore(), "users/user-a"), {
      subscription: { tier: "cloud_subscriber" },
    });
    await setDoc(doc(context.firestore(), "users/user-b"), {
      subscription: { tier: "cloud_subscriber" },
    });
    await setDoc(doc(context.firestore(), "cases/legacy-mismatched-owner"), {
      ownerUid: "user-a",
      userId: "user-b",
      cuid: CNR,
      cnrNumber: CNR,
      caseNumber: CNR,
      cloudStorageMode: "full",
      caseTitle: "Owner A confidential case",
      clientName: "Private client A",
    });
  });

  const dbA = testEnv.authenticatedContext("user-a").firestore();
  const dbB = testEnv.authenticatedContext("user-b").firestore();
  await assertSucceeds(getDoc(doc(dbA, "cases/legacy-mismatched-owner")));
  await assertFails(getDoc(doc(dbB, "cases/legacy-mismatched-owner")));
});

test("the same CNR can exist in two independent advocate records", async () => {
  const dbA = testEnv.authenticatedContext("user-a").firestore();
  const dbB = testEnv.authenticatedContext("user-b").firestore();
  await assertSucceeds(createRegisteredCase(dbA, "a-record", freeStub("user-a", "a-record")));
  await assertSucceeds(createRegisteredCase(dbB, "b-record", freeStub("user-b", "b-record")));
  await assertSucceeds(getDoc(doc(dbA, "cases/a-record")));
  await assertSucceeds(getDoc(doc(dbB, "cases/b-record")));
  await assertFails(getDoc(doc(dbA, "cases/b-record")));
  await assertFails(getDoc(doc(dbB, "cases/a-record")));
});

test("CNR registry can be created atomically only for its matching owned case", async () => {
  const db = testEnv.authenticatedContext("user-a").firestore();
  const batch = writeBatch(db);
  batch.set(doc(db, "cases/case-a"), freeStub("user-a", "case-a"));
  batch.set(doc(db, `users/user-a/case_cuid_registry/${CNR}`), { uid: "user-a", cuid: CNR, caseId: "case-a", updatedAt: now() });
  await assertSucceeds(batch.commit());
});

test("a CNR-only transfer stub can be re-keyed atomically to a pending local record", async () => {
  const db = testEnv.authenticatedContext("user-a").firestore();
  await createRegisteredCase(db, "transfer-stub", freeStub("user-a", "transfer-stub"));
  const batch = writeBatch(db);
  batch.delete(doc(db, "cases/transfer-stub"));
  batch.set(doc(db, "cases/local-case"), freeStub("user-a", "local-case"));
  batch.update(doc(db, `users/user-a/case_cuid_registry/${CNR}`), {
    uid: "user-a", cuid: CNR, caseId: "local-case", updatedAt: now(),
  });
  await assertSucceeds(batch.commit());
  await assertFails(getDoc(doc(db, "cases/transfer-stub")));
  await assertSucceeds(getDoc(doc(db, "cases/local-case")));
});

test("a full cloud record cannot be replaced by a different case ID", async () => {
  const db = testEnv.authenticatedContext("user-subscriber").firestore();
  await createRegisteredCase(db, "full-case", {
    ownerUid: "user-subscriber", userId: "user-subscriber", cuid: CNR,
    cnrNumber: CNR, caseNumber: CNR, cloudStorageMode: "full",
    caseTitle: "Private subscriber case", clientName: "Client A",
  });
  const batch = writeBatch(db);
  batch.delete(doc(db, "cases/full-case"));
  batch.set(doc(db, "cases/other-case"), freeStub("user-subscriber", "other-case"));
  batch.update(doc(db, `users/user-subscriber/case_cuid_registry/${CNR}`), {
    uid: "user-subscriber", cuid: CNR, caseId: "other-case", updatedAt: now(),
  });
  await assertFails(batch.commit());
});

test("CNR registry cannot point to a missing or foreign case", async () => {
  const db = testEnv.authenticatedContext("user-a").firestore();
  await assertFails(setDoc(doc(db, `users/user-a/case_cuid_registry/${CNR}`), {
    uid: "user-a", cuid: CNR, caseId: "missing-case", updatedAt: now(),
  }));
  await assertFails(setDoc(doc(db, `users/user-b/case_cuid_registry/${CNR}`), {
    uid: "user-b", cuid: CNR, caseId: "case-a", updatedAt: now(),
  }));
});

test("LED-ID directory allows known-ID lookup but blocks global enumeration", async () => {
  const db = testEnv.authenticatedContext("user-a").firestore();
  await assertSucceeds(getDoc(doc(db, "led_id_directory/0042-2026")));
  await assertFails(getDocs(collection(db, "led_id_directory")));
});


test("users are private and profile updates are field-restricted", async () => {
  await testEnv.withSecurityRulesDisabled(async (context) => {
    await setDoc(doc(context.firestore(), "users/user-a"), {
      name: "Advocate A", subscription: { tier: "free" }, ledId: "0001-2026",
    });
  });

  const dbA = testEnv.authenticatedContext("user-a").firestore();
  const dbB = testEnv.authenticatedContext("user-b").firestore();

  await assertSucceeds(getDoc(doc(dbA, "users/user-a")));
  await assertFails(getDoc(doc(dbB, "users/user-a")));
  await assertSucceeds(setDoc(doc(dbA, "users/user-a"), { name: "Advocate A2", updatedAt: now() }, { merge: true }));
  await assertFails(setDoc(doc(dbA, "users/user-a"), { subscription: { tier: "cloud_subscriber" } }, { merge: true }));
  await assertFails(setDoc(doc(dbA, "users/user-a"), { ledId: "0002-2026" }, { merge: true }));
  await assertFails(deleteDoc(doc(dbA, "users/user-a")));
});

test("clients are user-scoped and cannot be reassigned or deleted as documents", async () => {
  const dbA = testEnv.authenticatedContext("user-a").firestore();
  const dbB = testEnv.authenticatedContext("user-b").firestore();

  await assertSucceeds(setDoc(doc(dbA, "clients/client-a"), {
    userId: "user-a", name: "Client A", type: "litigant", phone: "123",
    email: "a@example.com", address: "Addr", notes: "note",
    isDeleted: false, createdAt: now(), updatedAt: now(),
  }));
  await assertSucceeds(getDoc(doc(dbA, "clients/client-a")));
  await assertFails(getDoc(doc(dbB, "clients/client-a")));
  await assertSucceeds(updateDoc(doc(dbA, "clients/client-a"), { name: "Client A2", updatedAt: now() }));
  await assertFails(updateDoc(doc(dbA, "clients/client-a"), { userId: "user-b" }));
  await assertFails(deleteDoc(doc(dbA, "clients/client-a")));
});

test("reminders are user-scoped and support completion toggles", async () => {
  const dbA = testEnv.authenticatedContext("user-a").firestore();
  const dbB = testEnv.authenticatedContext("user-b").firestore();

  await assertSucceeds(setDoc(doc(dbA, "reminders/reminder-a"), {
    userId: "user-a", title: "Hearing", dueDateTime: now(), isCompleted: false,
  }));
  await assertSucceeds(getDoc(doc(dbA, "reminders/reminder-a")));
  await assertFails(getDoc(doc(dbB, "reminders/reminder-a")));
  await assertSucceeds(updateDoc(doc(dbA, "reminders/reminder-a"), { isCompleted: true, updatedAt: now() }));
  await assertFails(updateDoc(doc(dbA, "reminders/reminder-a"), { userId: "user-b" }));
  await assertSucceeds(deleteDoc(doc(dbA, "reminders/reminder-a")));
});

test("todos are user-scoped", async () => {
  const dbA = testEnv.authenticatedContext("user-a").firestore();
  const dbB = testEnv.authenticatedContext("user-b").firestore();

  await assertSucceeds(setDoc(doc(dbA, "todos/todo-a"), {
    userId: "user-a", title: "Task", isCompleted: false, createdAt: now(),
  }));
  await assertSucceeds(getDoc(doc(dbA, "todos/todo-a")));
  await assertFails(getDoc(doc(dbB, "todos/todo-a")));
  await assertSucceeds(updateDoc(doc(dbA, "todos/todo-a"), { isCompleted: true, updatedAt: now() }));
  await assertFails(updateDoc(doc(dbA, "todos/todo-a"), { userId: "user-b" }));
  await assertSucceeds(deleteDoc(doc(dbA, "todos/todo-a")));
});

test("fees and fee transactions are owner-scoped", async () => {
  const dbA = testEnv.authenticatedContext("user-a").firestore();
  const dbB = testEnv.authenticatedContext("user-b").firestore();

  await assertSucceeds(setDoc(doc(dbA, "fees/fee-a"), {
    userId: "user-a", clientName: "Client", caseTitle: "Case", services: [],
    agreedTotal: 100, collectedTotal: 0, pendingTotal: 100, status: "unpaid",
    createdAt: now(), updatedAt: now(),
  }));
  await assertSucceeds(getDoc(doc(dbA, "fees/fee-a")));
  await assertFails(getDoc(doc(dbB, "fees/fee-a")));

  await assertSucceeds(setDoc(doc(dbA, "fees/fee-a/transactions/tx-a"), {
    amount: 25, paymentDate: now(), paymentMode: "Cash",
  }));
  const txSnap = await getDoc(doc(dbA, "fees/fee-a/transactions/tx-a"));
  assert.equal(typeof txSnap.exists === "function" ? txSnap.exists() : txSnap.exists, true);
  await assertFails(getDoc(doc(dbB, "fees/fee-a/transactions/tx-a")));

  const batch = writeBatch(dbA);
  batch.delete(doc(dbA, "fees/fee-a/transactions/tx-a"));
  batch.delete(doc(dbA, "fees/fee-a"));
  await assertSucceeds(batch.commit());
});

test("teams, groups, messages and activity are membership-scoped", async () => {
  const dbA = testEnv.authenticatedContext("user-a").firestore();

  await assertSucceeds(setDoc(doc(dbA, "teams/team-a"), {
    name: "Team A", lawFirm: "Firm", description: "Desc",
    ownerId: "user-a", memberCount: 1, isActive: true,
    createdAt: now(), updatedAt: now(),
  }));
  await assertSucceeds(setDoc(doc(dbA, "teams/team-a/members/user-a"), {
    userId: "user-a", identityType: "firebase_uid", teamId: "team-a",
    role: "owner", displayName: "Advocate A", email: "a@example.com",
    phone: "", ledId: "", advocateType: "Managing Partner", isActive: true,
    joinedAt: now(), permissions: { canCreateCases: true, canDeleteCases: true, canInviteMembers: true, canExportAudit: true },
  }));
  await assertSucceeds(setDoc(doc(dbA, "teams/team-a/activity/act-a"), {
    teamId: "team-a", actorId: "user-a", actorName: "Advocate A",
    action: "created_team", targetTitle: "Team A", meta: {}, timestamp: now(),
  }));
  await assertSucceeds(setDoc(doc(dbA, "teams/team-a/groups/group-a"), {
    teamId: "team-a", name: "Civil", practiceArea: "Civil",
    description: "", memberIds: ["user-a"], caseCount: 0, createdAt: now(),
  }));
  await assertSucceeds(setDoc(doc(dbA, "teams/team-a/messages/msg-a"), {
    teamId: "team-a", senderId: "user-a", senderName: "Advocate A",
    text: "Hello", type: "text", sentAt: now(),
  }));

  const dbB = testEnv.authenticatedContext("user-b").firestore();
  await assertFails(getDoc(doc(dbB, "teams/team-a")));
  await assertFails(getDoc(doc(dbB, "teams/team-a/members/user-a")));
});

test("support tickets are user-scoped and status is server-controlled", async () => {
  const dbA = testEnv.authenticatedContext("user-a").firestore();
  const dbB = testEnv.authenticatedContext("user-b").firestore();

  await assertSucceeds(setDoc(doc(dbA, "support_requests/user-a/tickets/ticket-a"), {
    userId: "user-a", type: "bug", category: "app", subject: "Subject",
    message: "Message", status: "pending", createdAt: now(),
  }));
  await assertSucceeds(getDoc(doc(dbA, "support_requests/user-a/tickets/ticket-a")));
  await assertFails(getDoc(doc(dbB, "support_requests/user-a/tickets/ticket-a")));
  await assertFails(updateDoc(doc(dbA, "support_requests/user-a/tickets/ticket-a"), { status: "resolved" }));
});

test("LED-ID directory supports known lookup but not enumeration or reassignment", async () => {
  const dbB = testEnv.authenticatedContext("user-b").firestore();
  const dbA = testEnv.authenticatedContext("user-a").firestore();

  await assertSucceeds(getDoc(doc(dbB, "led_id_directory/0042-2026")));
  await assertFails(getDocs(collection(dbB, "led_id_directory")));
  await assertSucceeds(updateDoc(doc(dbB, "led_id_directory/0042-2026"), {
    name: "Advocate B2", advocateType: "Senior", updatedAt: now(),
  }));
  await assertFails(updateDoc(doc(dbA, "led_id_directory/0042-2026"), {
    name: "Hijack", updatedAt: now(),
  }));
  await assertFails(setDoc(doc(dbB, "led_id_directory/0099-2026"), {
    uid: "user-b", name: "New", profileCompleted: true,
  }));
  await assertFails(deleteDoc(doc(dbB, "led_id_directory/0042-2026")));
});

test("cross-user case access is denied", async () => {
  const dbA = testEnv.authenticatedContext("user-a").firestore();
  await createRegisteredCase(dbA, "case-cross", freeStub("user-a", "case-cross"));

  const dbB = testEnv.authenticatedContext("user-b").firestore();
  await assertFails(getDoc(doc(dbB, "cases/case-cross")));
});
test("subscription: user can read own subscription", async () => {
  await testEnv.withSecurityRulesDisabled(async (context) => {
    const db = context.firestore();
    await setDoc(doc(db, "subscriptions/user-a"), { planId: "starter" });
  });
  const db = testEnv.authenticatedContext("user-a").firestore();
  await assertSucceeds(getDoc(doc(db, "subscriptions/user-a")));
});

test("subscription: user cannot read another user's subscription", async () => {
  await testEnv.withSecurityRulesDisabled(async (context) => {
    const db = context.firestore();
    await setDoc(doc(db, "subscriptions/user-b"), { planId: "starter" });
  });
  const db = testEnv.authenticatedContext("user-a").firestore();
  await assertFails(getDoc(doc(db, "subscriptions/user-b")));
});

test("subscription: client cannot write subscription", async () => {
  const db = testEnv.authenticatedContext("user-a").firestore();
  await assertFails(setDoc(doc(db, "subscriptions/user-a"), { planId: "legend" }));
});

test("quotation: client cannot create quotation", async () => {
  const db = testEnv.authenticatedContext("user-a").firestore();
  await assertFails(setDoc(doc(db, "quotations/q1"), { customerUid: "user-a", status: "approved" }));
});

test("billing record: client cannot write billing record", async () => {
  const db = testEnv.authenticatedContext("user-a").firestore();
  await assertFails(setDoc(doc(db, "billing_records/b1"), { customerUid: "user-a", amount: 100 }));
});

test("admin audit log: client cannot read or write", async () => {
  await testEnv.withSecurityRulesDisabled(async (context) => {
    const db = context.firestore();
    await setDoc(doc(db, "admin_audit_log/e1"), { action: "test" });
  });
  const db = testEnv.authenticatedContext("user-a").firestore();
  await assertFails(getDoc(doc(db, "admin_audit_log/e1")));
  await assertFails(setDoc(doc(db, "admin_audit_log/e2"), { action: "x" }));
});

test("enterprise enquiry: user can create own enquiry", async () => {
  const db = testEnv.authenticatedContext("user-a").firestore();
  await assertSucceeds(setDoc(doc(db, "enterprise_enquiries/e1"), { customerUid: "user-a", firmName: "Acme" }));
});

test("enterprise enquiry: user cannot create enquiry for another user", async () => {
  const db = testEnv.authenticatedContext("user-a").firestore();
  await assertFails(setDoc(doc(db, "enterprise_enquiries/e2"), { customerUid: "user-b", firmName: "Other" }));
});
