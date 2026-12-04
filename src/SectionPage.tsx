import "bootstrap/dist/css/bootstrap.css";
import { useCallback, useContext, useEffect, useRef, useState } from "react";
import * as React from "react";
import Col from "react-bootstrap/Col";
import Tab from "react-bootstrap/Tab";
import Tabs from "react-bootstrap/Tabs";

import Container from "react-bootstrap/Container";
import Row from "react-bootstrap/Row";
import { Link, Navigate } from "react-router-dom";
import type { ID, SectionDetails } from "./models";
import SectionJoinCallButtons from "./SectionJoinCallButtons";
import SectionAttendance from "./SectionAttendance";
import SectionRoster from "./SectionRoster";
import SectionTabSettings from "./SectionTabSettings";
import SectionStateContext from "./SectionStateContext";
import SectionCard from "./SectionCard";
import StateContext from "./StateContext";
import Tags from "./Tags";
import useSectionAPI from "./useSectionAPI";

type Props = {
  id: ID;
};

export default function SectionPage({ id }: Props): React.ReactNode {
  const state = useContext(StateContext);
  const isStaff = state.currentUser?.isStaff === true;

  const [section, setSection] = useState<SectionDetails | null>(null);
  // The section that couldn't be loaded, e.g. one that was deleted; the error
  // at the top of the page says why.
  const [failedId, setFailedId] = useState<ID | null>(null);

  // Set when a section arrives, so the page can tell a failed load from a slow one.
  const loaded = useRef(false);
  const showSection = useCallback((loadedSection: SectionDetails) => {
    loaded.current = true;
    setSection(loadedSection);
  }, []);
  const fetchSection = useSectionAPI("fetch_section", showSection);

  useEffect(() => {
    // Students are sent home below; the server would refuse them anyway.
    if (!isStaff) {
      return;
    }
    let current = true;
    loaded.current = false;
    fetchSection({ section_id: id }).then(() => {
      if (current && !loaded.current) {
        setFailedId(id);
      }
    });
    return () => {
      current = false;
    };
  }, [id, isStaff, fetchSection]);

  if (!isStaff) {
    return <Navigate to="/" replace />;
  }

  if (failedId === id) {
    return (
      <Container className="my-4">
        <h1 className="h3">Couldn&apos;t open section #{id}</h1>
        <p>The message above says why.</p>
        <Link to="/" className="btn btn-primary">
          Back to course home
        </Link>
      </Container>
    );
  }

  if (section == null) {
    return null;
  }

  return (
    <SectionStateContext.Provider value={{ ...section, updateState: setSection }}>
      <Container>
        <br />
        <Row>
          <Col>
            <h1>
              Section #{section.id}
              <Tags tags={section.tags} />
            </h1>
            <p>
              <SectionJoinCallButtons section={section} />
            </p>
            <div className="mb-3">
              <SectionCard section={section} />
            </div>
          </Col>
        </Row>
        <Tabs transition={false}>
          <Tab eventKey={section.id} title={`${section.name} Attendance`} key={section.id}>
            <SectionAttendance section={section} />
          </Tab>
          <Tab eventKey="roster" title="Roster">
            <SectionRoster section={section} />
          </Tab>
          {state.currentUser?.isAdmin ? (
            <Tab eventKey="settings" title="Settings">
              <SectionTabSettings section={section} />
            </Tab>
          ) : null}
        </Tabs>
      </Container>
    </SectionStateContext.Provider>
  );
}
