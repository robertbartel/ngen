#ifndef TEST_BMI_C_H
#define TEST_BMI_C_H

#include <stdint.h>
#include <string.h>

#define TRUE 1
#define FALSE 0
#define DEBUG 1

// Size of the bank of generic init params (config key and BMI variable name INIT_PARAM_01 .. INIT_PARAM_32)
#define INIT_PARAM_COUNT 32

struct test_bmi_c_model {
    // ***********************************************************
    // ***************** Non-dynamic allocations *****************
    // ***********************************************************

    // Epoch-based start time (BMI start time is considered 0.0)
    long epoch_start_time;
    int num_time_steps;
    double current_model_time;
    double model_end_time;
    int time_step_size;

    // ***********************************************************
    // ******************* Dynamic allocations *******************
    // ***********************************************************
    double* input_var_1;
    double* input_var_2;

    double* output_var_1;
    double* output_var_2;

    int param_var_1;
    double param_var_2;
    double* param_var_3;

    // Bank of generic, otherwise unused init params; each can be given in the init config file or set via
    // SetValue, so both ways of initializing can be compared.
    double init_params[INIT_PARAM_COUNT];
    // Benchmark mode (env var TEST_BMI_INIT_BENCH is set): the model advertises no input variables and
    // OUTPUT_VAR_2 reports init_checksum(), so what an instance was initialized with can be observed.
    int init_bench_mode;

    double mass_stored; // Mass balance variable, for testing purposes
    double mass_leaked; //Mass balance variable, for testing purposes

    // Dynamic array to demonstrate the serialization visitor handling
    // variable-size fields. Kept small (allocated in Initialize) and
    // unused by any model logic — the point is to show the pattern
    // round-trips correctly. `n_cells` must serialize BEFORE `cells`
    // so restore has read the count by the time it reaches the array.
    int n_cells;
    double* cells;

    // Serialization support. No storage for the create/free trigger
    // variables — they're action signals with no stored state; the
    // SetValue dispatch short-circuits to the respective helper
    // without touching any field, and Get_value_ptr deliberately
    // does not handle them.
    char* serialized_state;
    int64_t serialized_size;

    // Used to verify that declaring SIZE as int32_t
    // (itemsize/nbytes = 4) still round-trips values up to
    // INT32_MAX correctly through the framework's int64_t slot.
    int32_t serialized_size_32bit;

    // Test-only (`test::restore_clock`): 1 restores the saved clock with the
    // rest of the state; 0 keeps the clock the model already has, emulating a
    // model that restores state but not time. The clock is always saved.
    int restore_clock;
};
typedef struct test_bmi_c_model test_bmi_c_model;

/**
 * Run this model into the future.
 *
 * @param model The model struct instance.
 * @param dt The number of seconds into the future to advance the model.
 * @return 0 if successful or 1 otherwise.
 */
extern int run(test_bmi_c_model* model, long dt);

/**
 * Checksum of the values the model is initialized with.
 *
 * The time config values plus the init param bank weighted by 1-based position, so that the same values
 * arriving by init config file or by SetValue give the same checksum.
 *
 * @param model The model struct instance.
 * @return The checksum.
 */
extern double init_checksum(const test_bmi_c_model* model);

#endif //TEST_BMI_C_H
