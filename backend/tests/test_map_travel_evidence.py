"""Issue #80: party routes require completed, source-grounded movement."""

import unittest

from test_map_generator import FakeDocument, edge_set, event, generate
from app.base_models.map_models import SpatialRelation
from app.functions.geographic_mapping.spatial_relation_extractor import extract_relations


class ConfirmedTravelTests(unittest.TestCase):
    def travel(self, text, places=None, **kwargs):
        places = places or ["Waterdeep", "Neverwinter"]
        return generate([event("trip", "travel", 0, 5, places, text)],
                        [FakeDocument(text, 0, 5)], **kwargs)

    def test_plans_cancellations_history_and_npc_movement_are_not_party_routes(self):
        rejected = [
            "We plan to travel from Waterdeep to Neverwinter.",
            "We will travel from Waterdeep to Neverwinter tomorrow.",
            "We were going to travel from Waterdeep to Neverwinter.",
            "If we travelled from Waterdeep to Neverwinter, we could meet the king.",
            "We didn't travel from Waterdeep to Neverwinter.",
            "We cancelled our journey from Waterdeep to Neverwinter.",
            "We travelled from Waterdeep toward Neverwinter but turned back before arriving.",
            "We abandoned travelling from Waterdeep to Neverwinter.",
            "In a flashback, we travelled from Waterdeep to Neverwinter.",
            "We remember when we travelled from Waterdeep to Neverwinter.",
            "Years ago, the party travelled from Waterdeep to Neverwinter.",
            "Last session, we travelled from Waterdeep to Neverwinter.",
            "The merchant travelled from Waterdeep to Neverwinter.",
            "The courier left Waterdeep and arrived in Neverwinter.",
            'The merchant said, "We travelled from Waterdeep to Neverwinter."',
            "We heard that the merchant travelled from Waterdeep to Neverwinter.",
            "The road from Waterdeep to Neverwinter is busy.",
            "We discussed Waterdeep and Neverwinter.",
        ]
        for text in rejected:
            for llm in (None, lambda *_: "travelled_to"):
                with self.subTest(text=text, llm=llm is not None):
                    kwargs = {"llm": llm} if llm else {}
                    graph = self.travel(text, **kwargs)
                    self.assertEqual(edge_set(graph, SpatialRelation.travelled_to), set())
                    # Places may still be shown; only an unsupported edge is rejected.
                    self.assertEqual(len(graph.nodes), 2)

    def test_distinct_arrivals_do_not_imply_a_trip_between_them(self):
        graph = generate([
            event("a", "travel", 0, 5, ["Waterdeep"], "We arrived in Waterdeep."),
            event("b", "travel", 10, 15, ["Neverwinter"], "We arrived in Neverwinter."),
        ], [])
        self.assertEqual(edge_set(graph, SpatialRelation.travelled_to), set())

    def test_an_explicit_departure_and_arrival_support_a_split_trip(self):
        graph = generate([
            event("a", "travel", 0, 5, ["Waterdeep"], "We left Waterdeep."),
            event("b", "travel", 10, 15, ["Neverwinter"], "We arrived in Neverwinter."),
        ], [])
        edge, = graph.edges
        self.assertEqual((edge.source, edge.target), ("waterdeep", "neverwinter"))
        self.assertIn("We left Waterdeep.", edge.evidence)
        self.assertIn("We arrived in Neverwinter.", edge.evidence)
        self.assertEqual(edge.source_event_ids, ["a", "b"])

    def test_a_cancelled_or_npc_leg_does_not_complete_a_pending_trip(self):
        for text in ["We cancelled our journey to Neverwinter.",
                     "The merchant arrived in Neverwinter.",
                     "In a flashback, we arrived in Neverwinter."]:
            graph = generate([
                event("a", "travel", 0, 5, ["Waterdeep"], "We left Waterdeep."),
                event("b", "travel", 10, 15, ["Neverwinter"], text),
                event("c", "travel", 20, 25, ["Baldur's Gate"], "We arrived in Baldur's Gate."),
            ], [])
            with self.subTest(text=text):
                self.assertEqual(edge_set(graph, SpatialRelation.travelled_to), set())

    def test_separate_trips_are_not_joined_by_their_mention_order(self):
        graph = generate([
            event("a", "travel", 0, 5, ["Waterdeep", "Neverwinter"],
                  "We travelled from Waterdeep to Neverwinter."),
            event("b", "travel", 10, 15, ["Silverymoon", "Luskan"],
                  "We travelled from Silverymoon to Luskan."),
        ], [])
        self.assertEqual(edge_set(graph, SpatialRelation.travelled_to),
                         {("waterdeep", "neverwinter"), ("silverymoon", "luskan")})

    def test_neighbouring_npc_transcript_is_not_used_as_party_travel(self):
        graph = generate([
            event("a", "travel", 0, 5, ["Waterdeep", "Neverwinter"],
                  "We discussed leaving Waterdeep for Neverwinter."),
        ], [FakeDocument("We discussed leaving Waterdeep for Neverwinter.", 0, 5),
            FakeDocument("The courier travelled from Waterdeep to Neverwinter.", 6, 10)])
        self.assertEqual(edge_set(graph, SpatialRelation.travelled_to), set())

    def test_a_summary_without_transcript_evidence_is_not_a_route(self):
        trip = event("a", "travel", 0, 5, ["Waterdeep", "Neverwinter"],
                     "We travelled from Waterdeep to Neverwinter.")
        trip.source_segments = []
        self.assertEqual(edge_set(generate([trip], []), SpatialRelation.travelled_to), set())

    def test_confirmed_routes_keep_direction_sources_and_repetition(self):
        graph = generate([
            event("a", "travel", 0, 5, ["Waterdeep", "Neverwinter"],
                  "We arrived in Neverwinter after leaving Waterdeep."),
            event("b", "travel", 10, 15, ["Waterdeep", "Neverwinter"],
                  "We travelled from Waterdeep to Neverwinter again."),
        ], [])
        edge, = graph.edges
        self.assertEqual((edge.source, edge.target, edge.count),
                         ("waterdeep", "neverwinter", 2))
        self.assertEqual(edge.source_event_ids, ["a", "b"])

    def test_llm_alone_cannot_authorize_a_travel_edge(self):
        for text in ["The tavern was our next stop once Waterdeep was behind us.",
                     "The merchant travelled from Waterdeep to Neverwinter.",
                     "We remember travelling from Waterdeep to Neverwinter."]:
            with self.subTest(text=text):
                self.assertEqual(extract_relations(
                    {0: (text, ["Waterdeep", "Neverwinter", "tavern"])},
                    llm=lambda *_: "travelled_to", travel={0}), {})

    def test_flashback_context_does_not_leak_across_sentences(self):
        text = "In a flashback to last year. We travelled from Waterdeep to Neverwinter."
        self.assertEqual(edge_set(self.travel(text), SpatialRelation.travelled_to), set())

    def test_npc_or_unresolved_third_person_pronouns_are_not_party_evidence(self):
        for text in [
            "They travelled from Waterdeep to Neverwinter.",
            "The merchant is on the road. They travelled from Waterdeep to Neverwinter.",
            "He travelled from Waterdeep to Neverwinter.",
            "She travelled from Waterdeep to Neverwinter.",
        ]:
            with self.subTest(text=text):
                self.assertEqual(edge_set(self.travel(text), SpatialRelation.travelled_to), set())

    def test_party_pronouns_can_continue_an_explicit_party_departure(self):
        text = "The party left Waterdeep. They arrived in Neverwinter."
        edge, = self.travel(text).edges
        self.assertEqual((edge.source, edge.target), ("waterdeep", "neverwinter"))

    def test_mixed_party_and_npc_subjects_keep_only_the_party_route(self):
        for text in [
            "We travelled from Waterdeep to Neverwinter and the courier travelled from Luskan to Silverymoon.",
            "The courier travelled from Luskan to Silverymoon and we travelled from Waterdeep to Neverwinter.",
        ]:
            with self.subTest(text=text):
                graph = self.travel(text, ["Waterdeep", "Neverwinter", "Luskan", "Silverymoon"])
                self.assertEqual(edge_set(graph, SpatialRelation.travelled_to),
                                 {("waterdeep", "neverwinter")})

    def test_ambiguous_alternatives_and_uncertain_movement_are_omitted(self):
        for text in [
            "We travelled from Waterdeep to Neverwinter or Luskan.",
            "Perhaps we travelled from Waterdeep to Neverwinter.",
            "We travelled from Waterdeep to Neverwinter to Luskan.",
        ]:
            with self.subTest(text=text):
                graph = self.travel(text, ["Waterdeep", "Neverwinter", "Luskan"])
                self.assertEqual(edge_set(graph, SpatialRelation.travelled_to), set())

    def test_cancellation_in_a_second_sentence_clears_pending_departure(self):
        graph = generate([
            event("a", "travel", 0, 5, ["Waterdeep"],
                  "We left Waterdeep. We turned back."),
            event("b", "travel", 10, 15, ["Neverwinter"], "We arrived in Neverwinter."),
        ], [])
        self.assertEqual(edge_set(graph, SpatialRelation.travelled_to), set())

    def test_flashback_can_span_events_and_explicit_present_resumes_routes(self):
        graph = generate([
            event("history", "dialogue", 0, 5, [], "In a flashback to last year."),
            event("old-trip", "travel", 10, 15, ["Waterdeep", "Neverwinter"],
                  "We travelled from Waterdeep to Neverwinter."),
            event("present-trip", "travel", 20, 25, ["Silverymoon", "Luskan"],
                  "Back to the present, we travelled from Silverymoon to Luskan."),
        ], [])
        self.assertEqual(edge_set(graph, SpatialRelation.travelled_to),
                         {("silverymoon", "luskan")})

    def test_non_travel_cancellation_without_locations_clears_pending_trip(self):
        graph = generate([
            event("a", "travel", 0, 5, ["Waterdeep"], "We left Waterdeep."),
            event("cancel", "quest", 6, 9, [], "We cancelled the journey."),
            event("b", "travel", 10, 15, ["Neverwinter"], "We arrived in Neverwinter."),
        ], [])
        self.assertEqual(edge_set(graph, SpatialRelation.travelled_to), set())

    def test_static_geography_is_preserved_when_travel_is_rejected(self):
        text = "The merchant travelled from Waterdeep to Neverwinter. Neverwinter is north of Waterdeep."
        graph = self.travel(text)
        self.assertEqual(edge_set(graph, SpatialRelation.travelled_to), set())
        self.assertEqual(edge_set(graph, SpatialRelation.north_of), {("neverwinter", "waterdeep")})

    def test_npc_clause_does_not_hand_its_pronoun_to_a_pending_party_departure(self):
        graph = generate([
            event("a", "travel", 0, 5, ["Waterdeep", "Neverwinter"],
                  "We left Waterdeep and the courier arrived in Neverwinter."),
            event("b", "travel", 10, 15, ["Luskan"], "They arrived in Luskan."),
        ], [])
        self.assertEqual(edge_set(graph, SpatialRelation.travelled_to), set())


if __name__ == "__main__":
    unittest.main()
