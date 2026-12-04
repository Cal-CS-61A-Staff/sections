"""Students joining a section at the same moment can't overfill it.

Only on Postgres, as in production: the other unit tests use SQLite, which lets
one transaction write at a time, so the race can't happen there. Set
TEST_POSTGRES_URL (e.g. postgresql://user@localhost/sections_test) to run these;
CI does. They create and drop the app's tables in that database.
"""

import os
import threading
import time
import unittest
from unittest.mock import patch

from server import state
from server.models import CourseConfig, Section, User, db
from tests.unit.support import CS61A, CourseTestCase, canvas_course

POSTGRES_URL = os.getenv("TEST_POSTGRES_URL")
# Long enough that both requests have checked the section's capacity before
# either commits, which is when the race happens.
RACE_WINDOW = 0.5


@unittest.skipUnless(POSTGRES_URL, "set TEST_POSTGRES_URL to run the Postgres tests")
class ConcurrentJoinTests(CourseTestCase):
    config = {"SQLALCHEMY_DATABASE_URI": POSTGRES_URL and POSTGRES_URL.replace(
        "postgresql://", "postgresql+psycopg2://", 1)}

    def setUp(self):
        super().setUp()
        db.session.add(CourseConfig(course="cs61a"))
        db.session.get(Section, self.section_id).capacity = 1
        students = [User(email=f"s{n}@test", name=f"S{n}", canvas_id=f"10{n}",
                         canvas_courses={str(CS61A): canvas_course("CS 61A", student=True)}) for n in (1, 2)]
        for student in students:
            student.set_role("cs61a", is_staff=False)
        db.session.add_all(students)
        db.session.commit()
        self.student_ids = [student.id for student in students]
        db.session.remove()

    def join_at_once(self):
        """Both students join the capacity-1 lab at the same moment; their responses."""
        clients = []
        for user_id in self.student_ids:
            client = self.app.test_client()
            with client.session_transaction() as browser:
                browser["_user_id"] = f"user-{user_id}"
                browser["signed_in_at"] = time.time()
            clients.append(client)

        start = threading.Barrier(len(clients))
        responses = [None] * len(clients)
        add = state.add_student_helper

        def slow_add(student, section):
            time.sleep(RACE_WINDOW)  # between the capacity check and the commit
            add(student, section)

        def join(n):
            start.wait()
            responses[n] = clients[n].post(f"/offerings/{CS61A}/api/join_section",
                                           json={"target_section_id": str(self.section_id)}).get_json()

        with patch.object(state, "add_student_helper", slow_add):
            threads = [threading.Thread(target=join, args=(n,)) for n in range(len(clients))]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=30)
        return responses

    def test_only_one_of_two_gets_the_last_seat(self):
        responses = self.join_at_once()
        self.assertEqual(sorted(response["success"] for response in responses), [False, True], responses)
        [refused] = [response for response in responses if not response["success"]]
        self.assertIn("already full", refused["message"])
        db.session.remove()
        self.assertEqual(len(db.session.get(Section, self.section_id).students), 1)
