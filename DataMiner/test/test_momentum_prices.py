"""Momentum breakout: config hash and tick-price helpers. No database."""
import dataclasses
from unittest import TestCase

from dataminer.momentum import (MomentumConfig, config_hash, emax_price, round_down_tick, round_up_tick,
                                trigger_price)


class TestTickRounding(TestCase):
    def test_round_up_to_next_cent(self):
        self.assertEqual(round_up_tick(50.101), 50.11)

    def test_round_up_keeps_exact_cent(self):
        self.assertEqual(round_up_tick(50.11), 50.11)

    def test_round_down_to_cent(self):
        self.assertEqual(round_down_tick(50.36055), 50.36)

    def test_round_down_keeps_exact_cent(self):
        self.assertEqual(round_down_tick(48.99), 48.99)

    def test_float_noise_does_not_cross_a_cent(self):
        self.assertEqual(round_up_tick(0.1 + 0.2), 0.30)
        self.assertEqual(round_down_tick(1.15 * 100 / 100), 1.15)


class TestPrdEntryExample(TestCase):
    """PRD §06 example: P=50.10 → T=50.11; ADR=5% → Emax=50.36."""

    def test_trigger_is_one_tick_above_pivot(self):
        self.assertEqual(trigger_price(50.10), 50.11)

    def test_emax_takes_the_tighter_cap(self):
        self.assertEqual(emax_price(50.11, 0.05, MomentumConfig()), 50.36)

    def test_emax_adr_cap_binds_for_low_adr(self):
        # 0.2 * 1% * 100 = 0.20 < 0.5% * 100 = 0.50
        self.assertEqual(emax_price(100.00, 0.01, MomentumConfig()), 100.20)


class TestConfigHash(TestCase):
    def test_equal_configs_hash_equal(self):
        self.assertEqual(config_hash(MomentumConfig()), config_hash(MomentumConfig()))

    def test_changed_field_changes_hash(self):
        a = MomentumConfig()
        self.assertNotEqual(config_hash(a), config_hash(dataclasses.replace(a, rs_min=0.97)))

    def test_hash_is_16_hex(self):
        h = config_hash(MomentumConfig())
        self.assertEqual(len(h), 16)
        int(h, 16)

    def test_hash_ignores_field_declaration_order(self):
        @dataclasses.dataclass(frozen=True)
        class AB:
            a: int = 1
            b: int = 2

        @dataclasses.dataclass(frozen=True)
        class BA:
            b: int = 2
            a: int = 1

        self.assertEqual(config_hash(AB()), config_hash(BA()))  # type: ignore[arg-type]

    def test_config_is_frozen(self):
        with self.assertRaises(dataclasses.FrozenInstanceError):
            MomentumConfig().rs_min = 0.5  # type: ignore[misc]
