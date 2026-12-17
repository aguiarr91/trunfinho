import json
import random

# Tiers e Finishes
T_COM, T_UNC, T_RAR, T_EPI, T_LEG, T_MYT = "common", "uncommon", "rare", "epic", "legendary", "mythic"
F_REG, F_FOI, F_MET, F_MIX = "REGULAR", "COSMIC_HOLO", "METALLIC_APEX", "APEX_HOLO"

# Tabela de Dusting / Reembolso (Mantida intacta)
REFUND_VALUES = {
    T_COM: {F_REG: 1, F_FOI: 2, F_MET: 4, F_MIX: 7},
    T_UNC: {F_REG: 7, F_FOI: 9, F_MET: 20, F_MIX: 30},
    T_RAR: {F_REG: 30, F_FOI: 35, F_MET: 70, F_MIX: 110},
    T_EPI: {F_REG: 110, F_FOI: 135, F_MET: 270, F_MIX: 430},
    T_LEG: {F_REG: 430, F_FOI: 500, F_MET: 1000, F_MIX: 1600},
    T_MYT: {F_REG: 1600, F_FOI: 2000, F_MET: 4000, F_MIX: 6500}
}

# Mapeamento dos graus de anomalia para os nomes reais no banco de dados
ANOMALY_GRADES_MAP = {
    "BASIC": ["ALL_EVEN", "ALL_ODD", "SINGLE_PAIR", "DOUBLE_PAIR", "TRIPLE_MATCH", "PALINDROME"],
    "HIGH_GRADE": ["ZERO_VOID", "ANTI_VOID", "PI_CONSTANT", "FIBONACCI_SPIRAL", "ALL_PRIMES", "GEOMETRIC_PROG", "ARITHMETIC_PROG", "DECIMAL_MONOLITH", "SINGULARITY_QUAD", "RESONANCE_QUAD"],
    "RELIC": ["TRIBUTE_USER", "TRIBUTE_PAI", "TRIBUTE_MAE", "TRIBUTE_IRMAO", "TRIBUTE_MIRTES", "RELIC_SERENITY"]
}

# 'ALL' junta todas as listas acima num único array
ANOMALY_GRADES_MAP["ALL"] = ANOMALY_GRADES_MAP["BASIC"] + ANOMALY_GRADES_MAP["HIGH_GRADE"] + ANOMALY_GRADES_MAP["RELIC"]


def generate_shopping_list(drop_config_json) -> list[dict]:
    """
    Reads the database JSON config, rolls RNG for each slot,
    and returns the exact parameters to fetch the cards.
    """
    # 1. Safely handle both String (SQLite/Raw) and Dict (asyncpg JSONB auto-parse)
    if isinstance(drop_config_json, str):
        try:
            config = json.loads(drop_config_json)
        except json.JSONDecodeError:
            raise ValueError("Error decoding the booster configuration.")
    else:
        config = drop_config_json

    shopping_list = []

    for slot in config.get("slots", []):
        # 2. Roll Tier (with fallback if empty)
        t_dict = slot.get("tier_weights")
        if not t_dict:
            t_dict = {"common": 100}  # Safe fallback

        tier_choices = list(t_dict.keys())
        tier_weights = list(t_dict.values())
        rolled_tier = random.choices(tier_choices, weights=tier_weights, k=1)[0]

        # 3. Roll Finish (with fallback if empty)
        f_dict = slot.get("finish_weights")
        if not f_dict:
            f_dict = {"REGULAR": 100}  # Safe fallback

        finish_choices = list(f_dict.keys())
        finish_weights = list(f_dict.values())
        rolled_finish = random.choices(finish_choices, weights=finish_weights, k=1)[0]

        # 4. Roll Anomaly
        anomaly_chance = slot.get("anomaly_chance", 0)
        anomaly_grade = slot.get("anomaly_grade", "NONE")

        is_anomaly = random.randint(1, 100) <= anomaly_chance

        shopping_list.append({
            "tier": rolled_tier,
            "finish": rolled_finish,
            "is_anomaly": is_anomaly,
            "anomaly_grade": anomaly_grade if is_anomaly else "NONE"
        })

    return shopping_list
